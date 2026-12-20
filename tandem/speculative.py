"""Speculative Pi Durable branching during app-launch waits in ContinuousLoop."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from freefall.commands import Command, parse_line
from freefall.providers.base import ProviderError
from tandem import screen
from tandem.stream_planner import TurnMetrics, _clean_line
from tandem.usage import token_counts

_VISUAL_ONLY_VERBS = frozenset({"click", "double", "drag", "scroll", "move", "hold", "release"})


@dataclass
class AdoptedPlan:
    """Pre-planned next-tick commands promoted from a winning Pi Durable fork."""

    lines: list[str]
    metrics: TurnMetrics
    target: str
    overlap_ms: int
    adopt_ms: int
    branch_ms: int


def matches_opened_target(view: screen.Snapshot | None, target: str, names: dict[str, str]) -> bool:
    """Deterministic ~0 ms check that the newly focused window matches `open <target>`."""
    if view is None or not target.strip():
        return False
    win = view.window or {}
    win_class = str(win.get("class", "")).strip().lower()
    win_title = str(win.get("title", "")).strip().lower()
    if win_class == "zenity" or any(el.get("layer") == "dialog" for el in view.table.elements.values()):
        return False

    cleaned = target.strip()
    lowered = cleaned.lower()
    if lowered.startswith("workspace "):
        return False
    if lowered.startswith("window "):
        want_addr = cleaned.split(None, 1)[1].strip().lower()
        return bool(want_addr) and str(win.get("address", "")).strip().lower() == want_addr

    candidates = {lowered}
    for key, value in names.items():
        if key.lower() == lowered or value.lower() == lowered:
            candidates.add(key.lower())
            candidates.add(value.lower())
    for candidate in candidates:
        if len(candidate) >= 2 and (candidate in win_class or candidate in win_title):
            return True
    return False


def speculative_lines_safe(lines: list[str], view: screen.Snapshot) -> bool:
    """Allow only commands that do not rely on unseen pixel coordinates or missing #N controls."""
    if not lines:
        return False
    for raw in lines:
        lowered = raw.strip().lower()
        if lowered in ("wait", "noop") or lowered.startswith(("consult ", "inspect", "recall ", "prefetch ")):
            return False
        cmd = parse_line(raw, width=view.frame.width, height=view.frame.height, elements=view.table)
        if not isinstance(cmd, Command):
            return False
        if cmd.verb in _VISUAL_ONLY_VERBS:
            return False
    return True


def _format_speculative_prompt(target: str, receipts: list[Any]) -> str:
    parts: list[str] = []
    if receipts:
        formatted = [
            f"- {r.line} -> {'ok' if r.ok else 'error'}" + (f": {r.detail}" if r.detail else "") for r in receipts
        ]
        parts.append("Receipts:\n" + "\n".join(formatted))
    parts.append(
        f"Speculative next tick while {target!r} opens: assume {target!r} opens focused and ready with no blocking "
        "dialog. Reply with command lines only (type, press, say, native, done) to continue the request, "
        "or reply WAIT if you must inspect the new window first."
    )
    return "\n".join(parts)


async def replay_lines(lines: list[str]) -> AsyncGenerator[str, None]:
    """Yield pre-planned lines through the normal ContinuousLoop execution loop."""
    for line in lines:
        yield line


class SpeculativeOpen:
    """Runs one speculative Pi Durable fork concurrently with `wait_for_change` after `open`."""

    def __init__(self, planner: Any, target: str, receipts: list[Any], *, before_seq: int) -> None:
        self.planner = planner
        self.target = target
        self.before_seq = before_seq
        self.branch = planner.branch()
        self.started_at = perf_counter()
        self._closed = False
        prompt = _format_speculative_prompt(target, receipts)
        self.task: asyncio.Task[str] = asyncio.create_task(self.branch.ask(prompt, preserve_images=True))

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if not self.task.done():
            self.task.cancel()
        with suppress(asyncio.CancelledError, ProviderError, OSError, RuntimeError):
            await self.task
        await self.branch.close()

    def _record_discarded_usage(self, record: dict[str, Any], reason: str) -> None:
        metrics = self.branch.last_metrics
        if metrics.input_tokens is not None or metrics.output_tokens is not None:
            record.setdefault("helpers", []).append(
                {
                    "planner": self.planner.name,
                    "kind": "speculative_discarded",
                    "reason": reason,
                    **token_counts(metrics),
                    "images": metrics.images,
                    "elapsed_ms": metrics.turn_ms,
                }
            )

    async def resolve(
        self,
        new_view: screen.Snapshot | None,
        names: dict[str, str],
        *,
        cancelled: Callable[[], bool],
        record: dict[str, Any],
    ) -> tuple[AdoptedPlan | None, dict[str, Any]]:
        """Decide deterministically whether to adopt or discard the in-flight speculative branch."""
        wait_done_at = perf_counter()
        overlap_ms = round((wait_done_at - self.started_at) * 1000)

        reason: str | None = None
        if cancelled():
            reason = "interrupted"
        elif new_view is None or new_view.frame.seq <= self.before_seq:
            reason = "no_change"
        elif not matches_opened_target(new_view, self.target, names):
            reason = "focus_mismatch"

        if reason is not None:
            await self.close()
            self._record_discarded_usage(record, reason)
            return None, {"status": "discarded", "reason": reason, "target": self.target, "overlap_ms": overlap_ms}

        try:
            reply = await self.task
        except (asyncio.CancelledError, ProviderError, OSError, RuntimeError) as exc:
            await self.close()
            self._record_discarded_usage(record, type(exc).__name__)
            return None, {
                "status": "discarded",
                "reason": type(exc).__name__,
                "target": self.target,
                "overlap_ms": overlap_ms,
            }

        branch_ms = round((perf_counter() - self.started_at) * 1000)
        lines = [cleaned for raw in reply.replace("\r", "\n").split("\n") if (cleaned := _clean_line(raw)) is not None]
        if cancelled():
            await self.close()
            self._record_discarded_usage(record, "interrupted")
            return None, {
                "status": "discarded",
                "reason": "interrupted",
                "target": self.target,
                "overlap_ms": overlap_ms,
                "branch_ms": branch_ms,
            }

        assert new_view is not None
        if not speculative_lines_safe(lines, new_view):
            await self.close()
            self._record_discarded_usage(record, "needs_view")
            return None, {
                "status": "discarded",
                "reason": "needs_view",
                "target": self.target,
                "overlap_ms": overlap_ms,
                "branch_ms": branch_ms,
            }

        t_adopt = perf_counter()
        await self.branch.adopt()
        adopt_ms = round((perf_counter() - t_adopt) * 1000)
        plan = AdoptedPlan(
            lines=lines,
            metrics=self.branch.last_metrics,
            target=self.target,
            overlap_ms=overlap_ms,
            adopt_ms=adopt_ms,
            branch_ms=branch_ms,
        )
        return plan, {
            "status": "adopted",
            "target": self.target,
            "overlap_ms": overlap_ms,
            "branch_ms": branch_ms,
            "adopt_ms": adopt_ms,
        }
