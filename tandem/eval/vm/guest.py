"""Guest endpoint for a synthetic Hyprland desktop."""

import asyncio
import json
import subprocess
from io import BufferedRWPair
from pathlib import Path

from freefall.safety.killswitch import KillSwitch
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.window import decline_confirmation, focus_window, require_guest
from tandem.intent import app_names, navigation_plan, normalize_voice
from tandem.omarchy import command, destination, navigate


async def prepare_desktop() -> None:
    """Create two persistent, visually distinct Wayland windows."""
    require_guest()
    for name, color in (("one", "153e70"), ("two", "7c2846")):
        await start_terminal(name, color, 1 if name == "one" else 2)


async def start_terminal(name: str, color: str, workspace: int) -> None:
    """Wait until the compositor places the terminal on its assigned workspace."""
    require_guest()
    terminal = subprocess.Popen(
        [
            "foot",
            f"--app-id=tandem-{name}",
            "-o",
            f"colors-dark.background={color}",
            "-o",
            "main.font=monospace:size=24",
            "sh",
            "-c",
            f"printf '\\n    TANDEM   /   WORKSPACE {name.upper()}\\n'; sleep infinity",
        ]
    )
    async with asyncio.timeout(22):
        while True:
            if terminal.poll() is not None:
                raise RuntimeError(f"Workspace {name} terminal exited")
            # The first software-rendered frame can stall compositor IPC.
            # Only retry the read-only fixture probe, never an action.
            try:
                windows = json.loads(await command("hyprctl", "-j", "clients"))
            except TimeoutError:
                continue
            if any(w["class"] == f"tandem-{name}" and w["workspace"]["id"] == workspace for w in windows):
                break
            await asyncio.sleep(0.2)


async def workspace_request(request: dict) -> dict:
    """Run one smoke check, respecting stop before either execution path."""
    require_guest()
    if request.get("continuous"):
        return await focus_window(request)
    plan = navigation_plan(normalize_voice(request["text"]), app_names())
    if not plan:
        return {"unmatched": True}
    if len(plan) != 1:
        return {"error": "Unexpected multi-action plan"}
    step = {}
    stop = KillSwitch()
    if request["stop"]:
        stop.trigger("QA interruption")
    try:
        await navigate(destination(plan[0]), stop, request["live"], step, confirm=decline_confirmation)
    except (RuntimeError, ValueError, OSError) as exc:
        step["error"] = str(exc)
        step["stopped"] = stop.stopped and str(exc) == "Stopped"
    return step


async def main() -> None:
    """Run one text request at a time, leaving the desktop still for capture."""
    require_guest()
    with Path("/dev/tandem").open("r+b", buffering=0) as port, BufferedRWPair(port, port) as channel:
        try:
            await prepare_desktop()
        except (OSError, RuntimeError, ValueError):
            send_message(channel, {"ready": False})
            raise
        send_message(channel, {"ready": True})
        while True:
            request = await asyncio.to_thread(read_message, channel)
            if request.get("trial"):
                from tandem.eval.vm.bridge import run_guest_trial

                try:
                    await start_terminal("three", "1c654d", 3)
                    if request.get("conversation"):
                        from tandem.eval.vm.conversation_guest import serve_conversation

                        await serve_conversation(channel, request)
                    else:
                        await run_guest_trial(channel, request)
                except (RuntimeError, OSError, ValueError) as exc:
                    send_message(channel, {"event": "error", "error": f"{type(exc).__name__}: {exc}"})
                    raise
                return
            step = await workspace_request(request)
            send_message(channel, step)


if __name__ == "__main__":
    asyncio.run(main())
