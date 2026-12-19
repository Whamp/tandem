"""Host-side QEMU lifetime, independent display capture and run metadata."""

import json
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from io import BufferedRWPair
from pathlib import Path

from PIL import Image

from tandem.eval.vm.boot import KERNEL, guest_command
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.workspaces import visible_workspace


def qmp_command(qmp: BufferedRWPair, name: str, **args: str) -> None:
    """Wait for the command reply, skipping asynchronous QEMU notifications."""
    send_message(qmp, {"execute": name, "arguments": args})
    while "event" in (reply := read_message(qmp)):
        continue
    if "return" not in reply:
        raise RuntimeError(reply)


def read_display(qmp: BufferedRWPair, output: Path) -> Image.Image:
    """Read the VGA framebuffer through the QEMU monitor outside the guest."""
    ppm = output / "display.ppm"
    qmp_command(qmp, "screendump", filename=str(ppm))
    with Image.open(ppm) as frame:
        frame.load()
    ppm.unlink()
    return frame


def sample_workspace(
    qmp: BufferedRWPair, output: Path, expected: int, *, unchanged: bool
) -> tuple[Image.Image, int | None]:
    """Allow repaint on a switch. Observe the full quiet window on a no-op."""
    deadline = time.monotonic() + (1.2 if unchanged else 3)
    previous = None
    while True:
        frame = read_display(qmp, output)
        seen = visible_workspace(frame)
        settled = seen != expected if unchanged else seen == previous == expected
        if settled or time.monotonic() >= deadline:
            return frame, seen if unchanged or seen == previous else None
        previous = seen
        time.sleep(0.12)


@contextmanager
def guest_session(output: Path) -> Generator[tuple[BufferedRWPair, BufferedRWPair], None, None]:
    """Boot a private guest, wait for its desktop, and reap it on every exit path."""
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        work = Path(tmp)
        log = stack.enter_context((output / "boot.log").open("wb"))
        proc = stack.enter_context(
            subprocess.Popen(guest_command(work), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        )
        stack.callback(proc.kill)

        def connect(name: str) -> BufferedRWPair:
            sock = stack.enter_context(socket.socket(socket.AF_UNIX))
            sock.settimeout(90)
            deadline = time.monotonic() + 10
            while True:
                try:
                    sock.connect(str(work / name))
                    return stack.enter_context(sock.makefile("rwb"))
                except (FileNotFoundError, ConnectionRefusedError):
                    if proc.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError(f"QEMU failed to start. See {output}/boot.log") from None
                    time.sleep(0.05)

        events, qmp = connect("events"), connect("qmp")
        if "QMP" not in read_message(qmp):
            raise RuntimeError("Missing QMP greeting")
        qmp_command(qmp, "qmp_capabilities")
        if read_message(events).get("ready") is not True:
            raise RuntimeError("Guest setup failed")
        yield events, qmp


def record_environment(output: Path, live: bool, *, planner: str | None = None, **settings: object) -> None:
    """Identify the software and settings that supplied the guest."""
    packages = ["omarchy-settings", "hyprland", "qemu-system-x86", "foot"]
    if planner:
        packages.extend(("quickshell", "wtype", "ydotool", "omacalc", "tesseract", "tesseract-data-eng"))
        settings["planner"] = planner
    if settings.get("conversations"):
        packages.extend(("omawrite", "folio", "zenity"))
    info = {
        "live": live,
        "kernel": KERNEL,
        "python": sys.version,
        "packages": subprocess.check_output(["pacman", "-Q", *packages], text=True).splitlines(),
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, text=True).strip(),
        **settings,
    }
    (output / "run.json").write_text(json.dumps(info, indent=2) + "\n")
