"""Guest side of the planner experiment. No model credentials or scoring rules."""

import asyncio
import subprocess
from collections.abc import AsyncGenerator
from io import BufferedIOBase

from freefall.commands import MUTATING, Command, parse_line
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem import hyprland
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.window import decline_confirmation, require_guest, run_loop
from tandem.omarchy import command, destination, navigate
from tandem.stream_planner import TurnMetrics


async def foreground() -> dict:
    """Report the current compositor state separately from the planner's observations."""
    window = await hyprland.query_json("activewindow")
    layers = await hyprland.query_json("layers")
    menu = any(
        layer["namespace"] == "omarchy-menu"
        for monitor in layers.values()
        for level in monitor["levels"].values()
        for layer in level
    )
    return {key: window.get(key) for key in ("class", "address", "at", "size", "title")} | {"menu": menu}


async def desktop_state() -> dict:
    """Report the foreground client and layer independently of the planner's view."""
    # Let the layer surface map before reading both Hyprland and the QEMU display.
    await asyncio.sleep(0.45)
    state = await foreground()
    return {"active": state["class"], "menu": state["menu"]}


class RemotePlanner:
    """Pass the normal continuous-loop prompts and replies over virtio-serial."""

    supports_images = False

    def __init__(self, channel: BufferedIOBase, request: dict, stop: KillSwitch) -> None:
        self.channel = channel
        self.name = request["planner"]
        self.stop = stop
        self.steal_focus = request["live"] and request["steal_focus"]
        self.has_thread = False
        self.last_metrics = TurnMetrics()

    async def warm(self) -> None:
        pass

    async def interrupt(self) -> None:
        pass

    def reset(self) -> None:
        self.has_thread = False

    async def exchange(self, event: str, **payload: object) -> dict:
        """Keep the screen watcher running while the host captures or plans."""
        send_message(self.channel, {"event": event, "state": await desktop_state(), **payload})
        return await asyncio.to_thread(read_message, self.channel)

    async def stream_turn(
        self, text: str, *, system_prompt: str, frame: Frame | None = None, extra_frames: tuple[Frame, ...] = ()
    ) -> AsyncGenerator[str, None]:
        reply = await self.exchange("plan", prompt=text, system=system_prompt)
        self.has_thread = True
        self.last_metrics = TurnMetrics(**reply["metrics"])
        for index, line in enumerate(reply["lines"]):
            if index:
                await self.exchange("checkpoint")
            command_line = parse_line(line)
            if self.steal_focus and isinstance(command_line, Command) and command_line.verb in MUTATING:
                # The pending action still refers to the first terminal's snapshot.
                require_guest()
                self.steal_focus = False
                step = {}
                await navigate(destination("Workspace 3"), self.stop, True, step, confirm=decline_confirmation)
                await self.exchange("focus-change", receipt=step)
            yield line


async def start_shell() -> None:
    """Wait for the real menu plugin before admitting the first request."""
    require_guest()
    shell = subprocess.Popen(["quickshell", "-n", "-p", "/usr/share/omarchy/shell"])
    async with asyncio.timeout(30):
        while True:
            if shell.poll() is not None:
                raise RuntimeError("Omarchy shell exited")
            try:
                if await command("omarchy-menu", "ping") == "ok":
                    break
            except (RuntimeError, TimeoutError):
                pass
            await asyncio.sleep(0.25)


async def run_guest_trial(channel: BufferedIOBase, request: dict) -> None:
    """Start the installed shell and run a single utterance on this desktop."""
    await start_shell()
    stop = KillSwitch()
    planner = RemotePlanner(channel, request, stop)
    trace = await run_loop(planner, request, stop, drive=True, ticks=7)
    send_message(channel, {"event": "result", "state": await desktop_state(), "trace": trace})
