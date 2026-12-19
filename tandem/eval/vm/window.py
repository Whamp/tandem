"""Exercise the continuous loop with a deterministic two-turn planner."""

from collections.abc import AsyncGenerator

from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem.continuous import ContinuousLoop
from tandem.intent import app_names
from tandem.stream_planner import TurnMetrics


class FocusPlanner:
    """Open the second terminal by class and wait for fresh visual feedback."""

    name = "fixture-focus"
    supports_images = True

    def __init__(self) -> None:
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
            yield 'open "tandem-two"'
        else:
            self.changed = frame.jpeg != self.before
            yield 'done "Checked window"'


async def focus_window(text: str, live: bool) -> dict:
    """Run a real perception and execution turn without a hosted model."""
    planner = FocusPlanner()
    trace = {}
    loop = ContinuousLoop(
        planner=planner,
        names=app_names(),
        live=live,
        drive=False,
        stop=KillSwitch(),
        on_trace=lambda _, record: trace.update(record),
        max_ticks=2,
    )
    try:
        await loop.start()
        await loop.submit_speech(text, wait=True)
    finally:
        await loop.stop_all()
    return {
        "outcome": trace.get("outcome"),
        "steps": trace.get("steps"),
        "changed": planner.changed,
        "image": bool(planner.before),
    }
