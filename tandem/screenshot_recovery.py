"""Read-only recall of recent planner observations within one spoken request."""

import json
import re

from freefall.types import Frame


class ScreenshotRecovery:
    """Keep six observation references, independent of the provider's image window."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.frames: dict[int, Frame] = {}
        self.pending: int | None = None

    def request(self, line: str) -> bool:
        match = re.fullmatch(r"recall #?([0-9]{1,6})", line)
        number = int(match[1]) if match else None
        if number is None or number not in self.frames or self.frames[number].meta.get("password"):
            return False
        self.pending = number
        return True

    def observe(self, tick: int, frame: Frame | None, seeds: tuple[Frame, ...]) -> tuple[str, tuple[Frame, ...]]:
        """Describe image order. Recall occupies a history slot, never the current slot."""
        wanted, self.pending = self.pending, None
        if not self.limit or not frame or not frame.jpeg or frame.meta.get("password"):
            self.frames.clear()
            return "", ()
        labels = []
        seeds = tuple(f for f in seeds if f.jpeg and not f.meta.get("password"))
        seeds = seeds[-(self.limit - 1) :] if self.limit > 1 else ()
        if wanted is not None:
            old = self.frames.get(wanted)
            if old and not old.meta.get("password"):
                seeds = (old,)
                labels.append(f"Recalled #{wanted} (penultimate image)")
            else:
                seeds = ()
                labels.append("Recall unavailable")
        elif seeds:
            labels.append("Earlier images, oldest first: " + ", ".join(_label(f, frame) for f in seeds))
        labels.append(f"Current #{tick} (last image) {_label(frame, frame)}. Only target this image.")
        if self.limit > 1:
            if len(self.frames) >= 6:
                del self.frames[next(iter(self.frames))]
            catalog = ", ".join(
                f"#{n} {_label(f, frame)}" for n, f in self.frames.items() if not f.meta.get("password")
            )
            if catalog:
                labels.append(
                    "Compare earlier views with the current view and action receipts to recover. "
                    "If needed, reply only recall N to review one prior view next turn. Available: " + catalog
                )
            self.frames[tick] = frame
        return "\n".join(labels), seeds


def _label(frame: Frame, current: Frame) -> str:
    return f"{json.dumps(frame.label)} {round((frame.t - current.t) * 1000):+d}ms"
