"""Guarded, verified app and workspace navigation on Omarchy."""

import asyncio
import configparser
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.decide.local import LocalDecider
from freefall.safety.killswitch import KillSwitch
from freefall.server.dispatch import WireGate, WireSink
from freefall.server.session import Session
from freefall.types import Frame
from tandem import hyprland
from tandem.intent import TARGETS, WEB_APPS

Confirmation = Callable[[str], Awaitable[bool]]


async def command_bytes(*args: str, stdin: bytes | None = None, capture: bool = True) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(10):
            output, _ = await proc.communicate(stdin)
    finally:
        if proc.returncode is None:
            proc.kill()
            # A cancelled screen read can leave a full stdout pipe. wait()
            # alone cannot finish until that pipe has been drained.
            await proc.communicate()
    if proc.returncode:
        raise RuntimeError(f"{args[0]} failed")
    return output or b""


async def command(*args: str) -> str:
    if len(args) >= 3 and args[0] == "hyprctl" and hyprland.socket_path() is not None:
        if len(args) == 3 and args[1] == "-j":
            return await hyprland.send_raw(f"j/{args[2]}")
        if args[1] == "dispatch":
            return await hyprland.dispatch(" ".join(args[2:]))
    return (await command_bytes(*args)).decode().strip()


async def launch_app(*args: str) -> None:
    """Wait for the launcher to exit. The app can inherit stdout and keep a pipe open for hours."""
    await command_bytes(*args, capture=False)


@dataclass(frozen=True)
class Destination:
    label: str
    window_class: str = ""
    launcher: tuple[str, ...] = ()
    address: str = ""

    async def current(self) -> str:
        if self.window_class or self.address:
            window = json.loads(await command("hyprctl", "-j", "activewindow"))
            return window.get("address" if self.address else "class", "")
        return "Workspace " + str(json.loads(await command("hyprctl", "-j", "activeworkspace"))["id"])

    async def activate(self, stop: KillSwitch) -> None:
        address = self.address
        if self.window_class:
            clients = json.loads(await command("hyprctl", "-j", "clients"))
            matches = [w["address"] for w in clients if w["class"] == self.window_class and w["mapped"]]
            if len(matches) > 1:
                raise RuntimeError(f"Multiple {self.label} windows are open")
            if not matches:
                if not stop.stopped:
                    await launch_app(*self.launcher)
                return
            address = matches[0]
        if address:
            if not re.fullmatch("0x[0-9a-fA-F]+", address):
                raise RuntimeError("Invalid Hyprland address")
            selector = f'window = "address:{address}"'
        else:
            selector = f'workspace = "{self.label.split()[-1]}"'
        if not stop.stopped:
            await command("hyprctl", "dispatch", f"hl.dsp.focus({{ {selector} }})")


def destination(label: str) -> Destination:
    if label not in TARGETS:
        raise ValueError("Unknown destination")
    if label == "Browser":
        return Destination(label, "chromium", ("omarchy-launch-browser",))
    if label == "T3 Code":
        return Destination(label, "com.t3tools.T3Code", ("gtk-launch", "com.t3tools.T3Code"))
    if label in WEB_APPS:
        entry = Path.home() / ".local/share/applications" / f"{label}.desktop"
        config = configparser.ConfigParser(interpolation=None)
        config.read(entry)
        wm_class = config.get("Desktop Entry", "StartupWMClass").strip()
        if not wm_class:
            raise ValueError(f"Cannot identify {label}")
        return Destination(label, wm_class, ("gio", "launch", str(entry)))
    return Destination(label)


async def ask_user(summary: str) -> bool:
    proc = await asyncio.create_subprocess_exec(
        "zenity",
        "--question",
        "--title=Tandem",
        "--no-markup",
        "--default-cancel",
        "--timeout=60",
        "--ok-label=Allow",
        "--cancel-label=Cancel",
        "--text=" + summary,
    )
    try:
        return await proc.wait() == 0
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


async def cua(tool: str, pid: int, address: str, **kwargs: Any) -> dict[str, Any]:
    args = dict(session="tandem-voice", pid=pid, window_id=int(address, 16), **kwargs)
    return json.loads(await command("cua-driver", "call", tool, json.dumps(args)))


class NavigationSession(Session):
    cmd_id = "c_000000000001"


class NavigationClient:
    """Send exactly one known destination through Freefall."""

    def __init__(
        self,
        target: Destination,
        stop: KillSwitch,
        live: bool,
        confirm: Confirmation = ask_user,
        *,
        confirmations: bool = True,
    ):
        self.target = target
        self.confirm = confirm
        self.confirmations = confirmations
        self.stop = stop
        self.line = f'open "{target.label}"'
        self.session = NavigationSession(Config(decider="local"), self)
        self.session.platform = "linux"
        self.session.confirmations = confirmations
        self.session.modes.add("background")
        self.session.mode = "background" if live else "dry-run"

    async def send(self, payload: str) -> None:
        message = json.loads(payload)
        data = message["data"]
        if message["type"] == "confirm.request":
            approved = not self.stop.stopped if not self.confirmations else await self.confirm(data["summary"])
            self.session.resolve(data["confirm_id"], approved)
        if message["type"] == "computer.commands":
            (item,) = data["cmds"]
            if self.session.mode != "background" or self.stop.stopped or item["line"] != self.line:
                raise RuntimeError("Navigation stopped")
            await self.target.activate(self.stop)
            self.session.resolve(item["cmd_id"], {"ok": True})

    async def dispatch(self) -> None:
        session = self.session
        frame = session.ring.push(Frame(b"", 1, 1, session.clock.now()))
        cmd = parse_line(self.line)
        if not isinstance(cmd, Command):
            raise ValueError("Invalid navigation command")
        gate = WireGate(session, LocalDecider())
        verdict = await gate.finalize(cmd, await gate.check(cmd, frame, context=self.target.label))
        if verdict.action != "allow":
            raise RuntimeError(verdict.reason)
        if session.mode == "dry-run":
            return
        sink = WireSink(session)
        sink.killswitch = self.stop
        sink.stopping = lambda: self.stop.stopped
        result = await sink.execute(cmd, frame)
        if result.error:
            raise RuntimeError(result.error)


async def navigate(
    target: Destination,
    stop: KillSwitch,
    live: bool,
    step: dict[str, Any],
    *,
    confirm: Confirmation = ask_user,
    confirmations: bool = True,
) -> None:
    """Require two consecutive observations of the requested foreground destination."""
    expected = target.address or target.window_class or target.label
    step.update(target=target.label, expected=expected, verified=False)
    if stop.stopped:
        raise RuntimeError("Stopped")
    client = NavigationClient(target, stop, live, confirm, confirmations=confirmations)
    if not live:
        await client.dispatch()
        return
    start = perf_counter()
    step["before"] = await target.current()
    if step["before"] != expected:
        await client.dispatch()
    matches = 0
    while not stop.stopped and perf_counter() - start < 5:
        step["after"] = await target.current()
        matches = matches + 1 if step["after"] == expected else 0
        if matches == 2:
            step.update(verified=True, elapsed_ms=round(1000 * (perf_counter() - start)))
            return
        await asyncio.sleep(0.06)
    raise RuntimeError(f"Could not verify {target.label}")
