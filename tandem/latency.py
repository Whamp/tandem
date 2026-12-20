"""Local monotonic times for a single continuous request."""

from time import perf_counter

from tandem.screen import Snapshot


class RequestLatency:
    """Observe the first changed frame after dispatch, including during execution."""

    def __init__(self, detected: float, *, speech_end: float | None = None, hearing_ms: int | None = None) -> None:
        self.detected = detected
        self.hearing_ms = hearing_ms
        self.speech_end = speech_end
        self.hold_ms: int | None = None
        self.dispatch_t: float | None = None
        self.dispatch_ms: int | None = None
        self.change_ms: int | None = None

    def elapsed(self) -> int:
        return round((perf_counter() - self.detected) * 1000)

    def observe(self, view: Snapshot) -> None:
        # The watcher timestamps each capture at its start on the session clock.
        # Accessibility-only updates reuse that timestamp and the old changed flag.
        if (
            self.dispatch_t is not None
            and view.frame.t >= self.dispatch_t
            and self.change_ms is None
            and view.frame.changed
        ):
            self.change_ms = self.elapsed()

    def report(self, record: dict) -> None:
        record["total_after_detection_ms"] = self.elapsed()
        if self.dispatch_ms is not None:
            record["first_input_ms"] = self.dispatch_ms
        if self.change_ms is not None:
            record["first_screen_change_ms"] = self.change_ms
        if self.hold_ms is not None:
            record["interrupt_hold_ms"] = self.hold_ms
        if self.hearing_ms is not None:
            record["hearing_ms"] = self.hearing_ms
        if self.speech_end is not None:
            pause = round((self.detected - self.speech_end) * 1000)
            record["endpoint_ms"] = pause
            record["after_speech_ms"] = {
                ("total_ms" if key == "total_after_detection_ms" else key): pause + record[key]
                for key in ("first_input_ms", "first_screen_change_ms", "total_after_detection_ms")
                if key in record
            }
