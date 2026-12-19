"""Exercise the continuous loop with a deterministic two-turn planner."""

from collections.abc import AsyncGenerator
from pathlib import Path

from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem.continuous import ContinuousLoop
from tandem.intent import app_names
from tandem.native_hub import NativeHub
from tandem.stream_planner import LoopPlanner, TurnMetrics


class FocusPlanner:
    """Perform one fixture action on the current desktop and observe its result."""

    name = "fixture-focus"
    supports_images = True

    def __init__(self, action: str = 'open "tandem-two"') -> None:
        self.action = action
        self.last_metrics = TurnMetrics()
        self.before = b""
        self.changed = False

    @property
    def has_thread(self) -> bool:
        return bool(self.before)

    async def warm(self) -> None:
        pass

    async def interrupt(self) -> None:
        pass

    def reset(self) -> None:
        self.before = b""
        self.changed = False

    async def stream_turn(
        self, text: str, *, system_prompt: str, frame: Frame | None = None, extra_frames: tuple[Frame, ...] = ()
    ) -> AsyncGenerator[str, None]:
        if not frame or not frame.jpeg:
            raise RuntimeError("No focused window image")
        if not self.before:
            self.before = frame.jpeg
            yield self.action
        else:
            self.changed = frame.jpeg != self.before
            yield 'done "Checked window"'


def require_guest() -> None:
    """Keep fixture setup and live loop entry points off the user's desktop."""
    if not Path("/run/tandem-vm").is_file():
        raise RuntimeError("Use python -m tandem.eval.vm on the host")


async def decline_confirmation(summary: str) -> bool:
    """An unattended guest has nobody to approve a confirmation."""
    return False


async def run_loop(planner: LoopPlanner, request: dict, stop: KillSwitch, *, drive: bool, ticks: int) -> dict:
    """Feed one request to the production loop and return its full execution trace."""
    require_guest()
    if request.get("stop"):
        stop.trigger("QA interruption")
    trace = {}
    loop = ContinuousLoop(
        planner=planner,
        names=app_names(),
        live=request["live"],
        drive=drive and request["live"],
        stop=stop,
        confirm=decline_confirmation,
        native_hub=NativeHub(providers=[]),
        on_trace=lambda _, record: trace.update(record),
        max_ticks=ticks,
    )
    try:
        await loop.start()
        await loop.watcher.refresh_now(refresh_windows=True)
        await loop.submit_speech(request["text"], wait=True)
    finally:
        await loop.stop_all()
    return trace


async def focus_window(request: dict) -> dict:
    """Run a real perception and execution turn without a hosted model."""
    planner = FocusPlanner()
    trace = await run_loop(planner, request, KillSwitch(), drive=False, ticks=2)
    return {**trace, "changed": planner.changed, "image": bool(planner.before)}
