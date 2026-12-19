"""Guest endpoint for a synthetic Hyprland desktop."""

import asyncio
import json
import subprocess
from pathlib import Path

from freefall.safety.killswitch import KillSwitch
from tandem.eval.vm.window import focus_window
from tandem.intent import app_names, navigation_plan, normalize_voice
from tandem.omarchy import command, destination, navigate


async def prepare_desktop() -> None:
    """Create two persistent, visually distinct Wayland windows."""
    for name, color in (("one", "153e70"), ("two", "7c2846")):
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
                if any(
                    w["class"] == f"tandem-{name}" and w["workspace"]["id"] == (1 if name == "one" else 2)
                    for w in windows
                ):
                    break
                await asyncio.sleep(0.2)


async def main() -> None:
    """Run one text request at a time, leaving the desktop still for capture."""
    if not Path("/run/tandem-vm").is_file():
        raise RuntimeError("Use python -m tandem.eval.vm on the host")
    with Path("/dev/ttyS1").open("r+b", buffering=0) as channel:
        try:
            await prepare_desktop()
        except (OSError, RuntimeError, ValueError):
            channel.write(b'{"ready":false}\n')
            raise
        channel.write(b'{"ready":true}\n')
        while line := channel.readline():
            request = json.loads(line)
            plan = navigation_plan(normalize_voice(request["text"]), app_names())
            step = {}
            if request.get("continuous"):
                step = await focus_window(request["text"], request["live"])
            elif not plan:
                step["unmatched"] = True
            elif len(plan) != 1:
                step["error"] = "Unexpected multi-action plan"
            else:
                stop = KillSwitch()
                if request["stop"]:
                    stop.trigger("QA interruption")
                try:
                    await navigate(destination(plan[0]), stop, request["live"], step)
                except (RuntimeError, ValueError, OSError) as exc:
                    step["error"] = str(exc)
                    step["stopped"] = stop.stopped and str(exc) == "Stopped"
            channel.write(json.dumps(step).encode() + b"\n")


if __name__ == "__main__":
    asyncio.run(main())
