"""Guarded, verified app and workspace navigation on Omarchy."""

import asyncio
import configparser
import json
import re
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.decide.local import LocalDecider
from freefall.elements import parse_table
from freefall.safety.killswitch import KillSwitch
from freefall.server.dispatch import WireGate, WireSink
from freefall.server.session import Session
from freefall.types import Frame
from tandem.intent import TARGETS, WEB_APPS


async def command(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE)
    output, _ = await proc.communicate()
    if proc.returncode:
        raise RuntimeError(f"{args[0]} failed")
    return output.decode().strip()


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
                    await command(*self.launcher)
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


@dataclass(frozen=True)
class Control:
    address: str
    pid: int
    token: str
    role: str
    label: str

    async def activate(self, stop: KillSwitch) -> None:
        window = json.loads(await command("hyprctl", "-j", "activewindow"))
        if window.get("address") != self.address or window.get("pid") != self.pid or stop.stopped:
            raise RuntimeError("Focus changed before pressing the control")
        result = await cua(
            "run_steps", self.pid, self.address, steps=[dict(tool="click", args=dict(element_token=self.token))]
        )
        if result.get("ok") is not True:
            raise RuntimeError("Could not press that control")


async def cua(tool: str, pid: int, address: str, **kwargs: Any) -> dict[str, Any]:
    args = dict(session="tandem-voice", pid=pid, window_id=int(address, 16), **kwargs)
    return json.loads(await command("cua-driver", "call", tool, json.dumps(args)))


class NavigationSession(Session):
    cmd_id = "c_000000000001"


class NavigationClient:
    """Send exactly one known destination or observed control through Freefall."""

    def __init__(self, target: Destination | Control, stop: KillSwitch, live: bool):
        self.target = target
        self.stop = stop
        self.line = "press #1" if isinstance(target, Control) else f'open "{target.label}"'
        self.session = NavigationSession(Config(decider="local"), self)
        self.session.platform = "linux"
        self.session.modes.add("background")
        self.session.mode = "background" if live else "dry-run"

    async def send(self, payload: str) -> None:
        message = json.loads(payload)
        data = message["data"]
        if message["type"] == "confirm.request":
            self.session.resolve(data["confirm_id"], False)
        if message["type"] == "computer.commands":
            (item,) = data["cmds"]
            if self.session.mode != "background" or self.stop.stopped or item["line"] != self.line:
                raise RuntimeError("Navigation stopped")
            if isinstance(self.target, Control) and item.get("element") != dict(table=self.session.id, n=1):
                raise RuntimeError("Unexpected element")
            await self.target.activate(self.stop)
            self.session.resolve(item["cmd_id"], {"ok": True})

    async def dispatch(self) -> None:
        session = self.session
        frame = session.ring.push(Frame(b"", 1, 1, session.clock.now()))
        table = None
        if isinstance(self.target, Control):
            button = dict(n=1, role=self.target.role, title=self.target.label, x=0, y=0, w=1, h=1)
            table = parse_table(dict(table=session.id, frame_seq=frame.seq, frame=[1, 1], elements=[button]))
        cmd = parse_line(self.line, elements=table)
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


async def navigate(target: Destination, stop: KillSwitch, live: bool, step: dict[str, Any]) -> None:
    """Require two consecutive observations of the requested foreground destination."""
    expected = target.address or target.window_class or target.label
    step.update(target=target.label, expected=expected, verified=False)
    if stop.stopped:
        raise RuntimeError("Stopped")
    client = NavigationClient(target, stop, live)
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
