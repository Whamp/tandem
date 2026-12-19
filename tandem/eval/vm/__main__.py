"""Run Tandem workspace checks in a fresh local QEMU guest."""

import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from io import BufferedRWPair
from pathlib import Path

from PIL import Image

from tandem.eval.vm.boot import KERNEL, check_host, guest_command
from tandem.eval.vm.workspaces import CASES, rescore_run, visible_workspace


def read_message(stream: BufferedRWPair) -> dict:
    """Read one framed response or fail on guest exit."""
    line = stream.readline()
    if not line:
        raise ConnectionError("VM disconnected")
    return json.loads(line)


def qmp_command(qmp: BufferedRWPair, name: str, **args: str) -> None:
    """Wait for the command reply, skipping asynchronous QEMU notifications."""
    qmp.write(json.dumps({"execute": name, "arguments": args}).encode() + b"\n")
    qmp.flush()
    while "event" in (reply := read_message(qmp)):
        continue
    if "return" not in reply:
        raise RuntimeError(reply)


def capture(qmp: BufferedRWPair, path: Path, expected: int) -> int | None:
    """Allow the compositor to repaint and require consecutive matching frames."""
    deadline = time.monotonic() + 3
    previous = None
    ppm = path.with_suffix(".ppm")
    while True:
        qmp_command(qmp, "screendump", filename=str(ppm))
        with Image.open(ppm) as frame:
            seen = visible_workspace(frame)
            if seen == previous == expected or time.monotonic() >= deadline:
                frame.save(path)
                ppm.unlink()
                return seen if seen == previous else None
        previous = seen
        time.sleep(0.12)


def exercise(events: BufferedRWPair, qmp: BufferedRWPair, output: Path, live: bool) -> None:
    """Compare action receipts against an independently captured screen route."""
    if "QMP" not in read_message(qmp):
        raise RuntimeError("Missing QMP greeting")
    qmp_command(qmp, "qmp_capabilities")
    if not read_message(events).get("ready"):
        raise RuntimeError("Guest setup failed")
    if capture(qmp, output / "00-start.png", 1) != 1:
        raise RuntimeError("Workspace one is not visible at startup")
    for index, case in enumerate(CASES, 1):
        request = case.request(live)
        name = case.name
        expected = case.expected(live)
        events.write(json.dumps(request).encode() + b"\n")
        events.flush()
        try:
            step = read_message(events)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"{name}: no guest receipt ({exc})") from exc
        path = output / f"{index:02}-{name}.png"
        seen = capture(qmp, path, expected)
        passed = case.accepts(step, seen, live)
        row = dict(
            case=name, request=request, receipt=step, expected=expected, visible=seen, image=path.name, passed=passed
        )
        with (output / "results.jsonl").open("a") as log:
            print(json.dumps(row), file=log)
        print(name, "PASS" if passed else "FAIL", "workspace", seen, flush=True)
        if not passed:
            raise RuntimeError(f"{name}: expected workspace {expected}, saw {seen}. Receipt: {step}")


def run_guest(output: Path, live: bool) -> None:
    """Keep sockets private and reap the guest on every exit path."""
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        work = Path(tmp)
        log = stack.enter_context((output / "boot.log").open("wb"))
        proc = stack.enter_context(
            subprocess.Popen(guest_command(work), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        )
        stack.callback(proc.kill)

        def connect(name: str) -> BufferedRWPair:
            sock = stack.enter_context(socket.socket(socket.AF_UNIX))
            sock.settimeout(60)
            deadline = time.monotonic() + 10
            while not (work / name).exists():
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"QEMU failed to start. See {output}/boot.log")
                time.sleep(0.05)
            sock.connect(str(work / name))
            return stack.enter_context(sock.makefile("rwb"))

        exercise(connect("events"), connect("qmp"), output, live)


def record_environment(output: Path, live: bool) -> None:
    """Identify which host packages and source revision supplied the guest."""
    (output / "run.json").write_text(
        json.dumps(
            {
                "live": live,
                "kernel": KERNEL,
                "python": sys.version,
                "packages": subprocess.check_output(
                    ["pacman", "-Q", "omarchy-settings", "hyprland", "qemu-system-x86", "foot"], text=True
                ).splitlines(),
                "revision": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, text=True
                ).strip(),
            },
            indent=2,
        )
        + "\n"
    )


def main() -> None:
    """Default to dry-run navigation even inside the VM."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rescore", type=Path, help="check an existing run without starting QEMU")
    mode.add_argument("--live", action="store_true", help="execute inside the disposable guest only")
    parser.add_argument("--output", type=Path, default=Path.home() / ".local/state/tandem/vm")
    args = parser.parse_args()
    if args.rescore:
        try:
            rescore_run(args.rescore)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.exit(1, f"Cannot verify {args.rescore}: {exc}\n")
        return
    try:
        check_host()
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    args.output.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=args.output.resolve(), prefix="run-"))
    print(output, flush=True)
    try:
        record_environment(output, args.live)
        run_guest(output, args.live)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        parser.exit(1, f"VM run failed: {exc}\nSee {output}/boot.log\n")


if __name__ == "__main__":
    main()
