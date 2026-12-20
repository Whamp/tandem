"""Run a persistent Tandem desktop conversation inside the disposable guest."""

import asyncio
import base64
import re
import subprocess
from collections.abc import AsyncGenerator
from io import BufferedIOBase

from freefall.commands import MUTATING, Command, parse_line
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem import hyprland
from tandem.continuous import ContinuousLoop
from tandem.eval.vm.bridge import foreground, start_shell
from tandem.eval.vm.protocol import command_in_view, read_message, send_message
from tandem.eval.vm.window import FocusPlanner, decline_confirmation, require_guest, run_loop
from tandem.intent import app_names
from tandem.inputs import pressed_keys
from tandem.native_hub import NativeHub
from tandem.stream_planner import TurnMetrics


async def show_dialog(*, entry: bool) -> None:
    """Open a real GTK input dialog or steal focus with an unexpected notification."""
    require_guest()
    args = ["--entry", "--text=Project name"] if entry else ["--info", "--text=The preview is ready."]
    title = "Tandem notes" if entry else "Preview ready"
    dialog = subprocess.Popen(["zenity", f"--title={title}", "--width=420", *args])
    async with asyncio.timeout(10):
        while (await hyprland.query_json("activewindow")).get("class") != "zenity":
            if dialog.poll() is not None:
                raise RuntimeError("Guest dialog exited before focus")
            await asyncio.sleep(0.04)


async def confirm_fixture(summary: str) -> bool:
    """Play a consenting user for navigation and edits on the disposable desktop.

    Phrases like "without submitting" can trigger confirmation even on opening
    Files. Only accept Return on a menu or the one-button notification.
    """
    require_guest()
    cmd = parse_line(summary.removesuffix(" (the focused element is unknown)"))
    if not isinstance(cmd, Command):
        return False
    keys = pressed_keys(cmd)
    if (cmd.verb == "open" and cmd.args["text"] == "Files") or keys == ("cmd", "space"):
        return True
    state = await foreground()
    if state["menu"]:
        return keys == ("return",)
    if state["class"] not in {"folio", "omawrite", "zenity"}:
        return False
    if state["class"] == "zenity" and state["title"] == "Preview ready":
        return keys == ("return",)
    return keys in {("control", "a"), ("control", "l"), ("delete",), ("forwarddelete",)} or (
        cmd.verb == "type" and re.fullmatch(r"[a-zA-Z0-9/._-]{1,64}", cmd.args["text"]) is not None
    )


def planner_image(frame: Frame) -> dict:
    """Serialize only the same non-sensitive focused images available to the local planner."""
    return {"jpeg": base64.b64encode(frame.jpeg).decode(), "width": frame.width, "height": frame.height}


class StreamingGuestPlanner:
    """Pull one line at a time. Closing this generator discards any unread provider output."""

    def __init__(self, channel: BufferedIOBase, settings: dict) -> None:
        self.channel = channel
        self.name = settings["planner"]
        self.supports_images = settings["images"]
        self.image_history = settings.get("image_history", 0)
        self.has_thread = False
        self.last_metrics = TurnMetrics()
        self.disturbance = ""
        self.interrupted = False
        self.loop: ContinuousLoop

    async def warm(self) -> None:
        pass

    async def finish_before_replan(self, stream: AsyncGenerator[str, None]) -> None:
        """Ask the host to finish the turn without creating more command checkpoints."""
        self.usage_only = True
        async for _ in stream:
            pass

    async def interrupt(self) -> None:
        self.interrupted = True

    def reset(self) -> None:
        self.has_thread = False

    async def stream_turn(
        self, text: str, *, system_prompt: str, frame: Frame | None = None, extra_frames: tuple[Frame, ...] = ()
    ) -> AsyncGenerator[str, None]:
        event: dict = {"event": "plan", "prompt": text, "system": system_prompt}
        self.interrupted = False
        self.usage_only = False
        context: dict = {}
        if frame:
            context["frame_size"] = [frame.width, frame.height]
            table = self.loop.planner_controls
            if table:
                context["controls"] = [(n, el.get("enabled", True)) for n, el in table.elements.items()]
        if self.supports_images:
            if frame and not frame.meta.get("password"):
                event["frame"] = planner_image(frame)
            event["earlier"] = [planner_image(f) for f in extra_frames if not f.meta.get("password")]
        try:
            while True:
                send_message(self.channel, event)
                reply = await asyncio.to_thread(read_message, self.channel)
                if reply.get("error"):
                    raise RuntimeError("Planner stream failed: " + reply["error"])
                if "line" not in reply:
                    return
                line = reply["line"]
                parsed = command_in_view(line, context)
                intervention = ""
                if self.disturbance and isinstance(parsed, Command) and parsed.verb in MUTATING:
                    intervention, self.disturbance = self.disturbance, ""
                    if intervention == "redirect":
                        await self.loop.on_speech_onset()
                    elif intervention == "popup":
                        await show_dialog(entry=False)
                        await self.loop.watcher.refresh_now(refresh_windows=True)
                send_message(
                    self.channel,
                    dict(event="before", line=line, state=await foreground(), intervention=intervention, **context),
                )
                await asyncio.to_thread(read_message, self.channel)
                yield line
                event = {"event": "next"}
                if (
                    self.usage_only
                    or line.strip().lower() == "noop"
                    or (parsed and parsed.verb == "done")
                    or (self.image_history and line.startswith("recall "))
                ):
                    event["usage_only"] = True
        finally:
            send_message(self.channel, {"event": "close", "interrupted": self.interrupted})
            final = await asyncio.to_thread(read_message, self.channel)
            self.has_thread = final["has_thread"]
            self.last_metrics = TurnMetrics(**final["metrics"])


async def serve_conversation(channel: BufferedIOBase, settings: dict) -> None:
    """Keep the watcher, planner and window history alive between transcripts."""
    require_guest()
    await start_shell()
    if settings["dialog"]:
        await show_dialog(entry=True)
    stop = KillSwitch()
    planner = StreamingGuestPlanner(channel, settings)
    trace: dict = {}
    loop = ContinuousLoop(
        planner=planner,
        names=app_names(),
        live=settings["live"],
        drive=settings["live"],
        stop=stop,
        confirm=confirm_fixture if settings["live"] else decline_confirmation,
        native_hub=NativeHub(providers=[]),
        on_trace=lambda _, record: trace.update(record),
    )
    planner.loop = loop
    try:
        await loop.start()
        await loop.watcher.refresh_now(refresh_windows=True)
        send_message(channel, dict(event="ready", state=await foreground()))
        while request := await asyncio.to_thread(read_message, channel):
            disturbance = request["disturbance"] if settings["live"] else ""
            if disturbance == "move-selection" and (await foreground())["menu"]:
                change = await run_loop(
                    FocusPlanner("press down"),
                    {"text": "Hey Tandem, move down one row.", "live": True},
                    stop,
                    drive=True,
                    ticks=2,
                )
                change["source"] = "vm-intervention"
                send_message(channel, dict(event="manual", trace=change, state=await foreground()))
                await asyncio.to_thread(read_message, channel)
            planner.disturbance = disturbance if disturbance in ("popup", "redirect") else ""
            trace.clear()
            await loop.submit_speech(request["text"], wait=True)
            trace["source"] = "vm-transcript"
            send_message(channel, dict(event="result", trace=trace, state=await foreground()))
    finally:
        await loop.stop_all()
    send_message(channel, {"event": "finished"})
