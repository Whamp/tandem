"""Benchmark increasing concurrency on realistic Skydive-style workflows.

Measures wall-clock latency, achieved peak concurrency, multi-way overlap,
factual accuracy, persistent-session memory, and token/USD costs as native read
and read-only subagent fan-out scale past the old 4-read and 2-subagent limits.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import tempfile
from dataclasses import dataclass
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw

from freefall.commands import Command, parse_line
from freefall.elements import ElementTable
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem.continuous import ContinuousLoop
from tandem.decisions import DecisionService, DesktopDecider
from tandem.durable_planner import HELPER_MODES, parse_image_history
from tandem.eval.vision_cost import estimate
from tandem.eval.vm.compare import MODELS, create_planner
from tandem.native_apps import CalendarProvider, DoneProvider, EmailProvider, SpotifyProvider
from tandem.native_executor import ExecutorProvider
from tandem.native_hub import NativeHub
from tandem.native_signal import SignalProvider
from tandem.screen import Snapshot
from tandem.t3 import T3Code
from tandem.usage import token_counts, totals

# Realistic heterogeneous latencies (seconds) per desktop app adapter.
APP_SPECS: dict[str, dict[str, Any]] = {
    "calendar": {
        "provider": CalendarProvider,
        "command": "calendar today",
        "delay_s": 0.45,
        "value": {
            "events": [
                {"title": "Design crit", "start": "10:15", "room": "Cedar"},
                {"title": "Launch sync", "start": "14:30", "room": "Redwood"},
            ]
        },
        "label": "today's calendar",
        "ask": "the Launch sync time (HH:MM)",
        "expect": ("14:30",),
    },
    "email": {
        "provider": EmailProvider,
        "command": "email recent",
        "delay_s": 0.38,
        "value": {
            "messages": [
                {
                    "handle": "E1",
                    "from": "Morgan",
                    "subject": "Launch sync update",
                    "snippet": "Moved to Redwood room; main blocker is webhook timeout.",
                }
            ]
        },
        "label": "recent email",
        "ask": "the email room and blocker",
        "expect": ("redwood", "webhook timeout"),
    },
    "executor": {
        "provider": ExecutorProvider,
        "command": "executor status",
        "delay_s": 0.34,
        "value": {"connected": True, "cluster": "staging-west", "healthy_nodes": 3, "tools": ["deploy", "health"]},
        "label": "Executor status",
        "ask": "the staging cluster name",
        "expect": ("staging-west",),
    },
    "signal": {
        "provider": SignalProvider,
        "command": "signal recent",
        "delay_s": 0.30,
        "value": {
            "messages": [{"handle": "S1", "from": "Devon", "text": "Slides uploaded; badge pickup is at 13:45."}]
        },
        "label": "recent Signal messages",
        "ask": "the Signal badge pickup time",
        "expect": ("13:45",),
    },
    "t3": {
        "provider": None,
        "name": "t3",
        "aliases": (),
        "summary": "T3 Code projects and threads",
        "help_text": 'T3 Code. Write ONE command:\nnative "t3 projects" (list projects)',
        "command": "t3 projects",
        "delay_s": 0.24,
        "value": {"projects": [{"name": "Aurora", "active_thread": "release-v2.4", "status": "tests green"}]},
        "label": "T3 projects",
        "ask": "the active T3 project name",
        "expect": ("aurora",),
    },
    "done": {
        "provider": DoneProvider,
        "command": "done open",
        "delay_s": 0.18,
        "value": {
            "open_count": 1,
            "cards": [{"handle": "D1", "title": "Finalize changelog", "owner": "Priya", "due": "16:00"}],
        },
        "label": "open Done cards",
        "ask": "the open Done card title",
        "expect": ("finalize changelog",),
    },
    "spotify": {
        "provider": SpotifyProvider,
        "command": "spotify status",
        "delay_s": 0.12,
        "value": {"player": "spotify", "playback_status": "Playing", "title": "Night Drive", "artist": "Synthwave"},
        "label": "Spotify status",
        "ask": "the currently playing Spotify track",
        "expect": ("night drive",),
    },
}

READ_TIERS: dict[str, tuple[str, ...]] = {
    "reads-2": ("calendar", "email"),
    "reads-4": ("calendar", "email", "done", "t3"),
    "reads-6": ("calendar", "email", "done", "t3", "signal", "executor"),
    "reads-7": ("calendar", "email", "done", "t3", "signal", "executor", "spotify"),
}


@dataclass(frozen=True)
class QuoteOption:
    name: str
    seats: int
    monthly: int
    months: int
    setup: int

    @property
    def total(self) -> int:
        return self.seats * self.monthly * self.months + self.setup

    def spec_text(self) -> str:
        return f"{self.name}: {self.seats} seats at ${self.monthly}/month for {self.months} months plus ${self.setup} setup"


QUOTE_OPTIONS: tuple[QuoteOption, ...] = (
    QuoteOption("Alpha", 14, 29, 6, 180),  # 2616
    QuoteOption("Beta", 12, 34, 6, 95),  # 2543 (cheapest among first 3)
    QuoteOption("Gamma", 18, 22, 6, 210),  # 2586
    QuoteOption("Delta", 15, 27, 6, 110),  # 2540 (cheapest among first 4)
    QuoteOption("Epsilon", 11, 37, 6, 130),  # 2572
    QuoteOption("Zeta", 16, 25, 6, 125),  # 2525 (cheapest overall)
)

SUBAGENT_TIERS: dict[str, int] = {
    "subagents-1": 1,
    "subagents-2": 2,
    "subagents-4": 4,
    "subagents-6": 6,
}

ALL_SCENARIOS = (
    *READ_TIERS.keys(),
    *SUBAGENT_TIERS.keys(),
    "skydive-brief",
    "fork-context",
    "fork-continue",
    "visual-history",
    "bg-compaction",
    "speculative-open",
    "jev-branch-pick",
)


class TimedFixtureApp:
    """Synthetic native app provider with realistic latency and optional serialization."""

    def __init__(self, key: str, *, gate: asyncio.Semaphore | None = None) -> None:
        spec = APP_SPECS[key]
        cls = spec["provider"]
        self.key = key
        self.name = cls.name if cls is not None else spec["name"]
        self.aliases = cls.aliases if cls is not None else spec["aliases"]
        self.summary = cls.summary if cls is not None else spec["summary"]
        self.help_text = cls.help_text if cls is not None else spec["help_text"]
        self.command = spec["command"]
        self.delay_s = float(spec["delay_s"])
        self.value = spec["value"]
        self._gate = gate
        self.spans: list[tuple[float, float]] = []
        self.calls: int = 0

    def available(self) -> bool:
        return True

    def begin_request(self) -> None:
        pass

    async def close(self) -> None:
        pass

    def confirmation(self, text: str) -> str | None:
        return None

    async def execute(self, text: str, stop: Any) -> Any:
        if text != self.command:
            raise ValueError(f"Unsupported fixture operation: {text}")
        self.calls += 1
        if self._gate is not None:
            async with self._gate:
                start = perf_counter()
                await asyncio.sleep(self.delay_s)
                self.spans.append((start, perf_counter()))
                return self.value
        start = perf_counter()
        await asyncio.sleep(self.delay_s)
        self.spans.append((start, perf_counter()))
        return self.value


class SerializedHelperProxy:
    """Benchmark-only wrapper that forces subagent calls to run serially under `--serial`."""

    def __init__(self, inner: Any, gate: asyncio.Semaphore) -> None:
        self._inner = inner
        self._gate = gate

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def last_metrics(self) -> Any:
        return self._inner.last_metrics

    async def stream_turn(self, *args: Any, **kwargs: Any):
        async with self._gate:
            async for line in self._inner.stream_turn(*args, **kwargs):
                yield line

    async def close(self) -> None:
        await self._inner.close()


class SerializedPlannerProxy:
    """Benchmark-only planner proxy serializing `assistant()` helpers without altering production code."""

    def __init__(self, inner: Any, gate: asyncio.Semaphore) -> None:
        self._inner = inner
        self._gate = gate

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def has_thread(self) -> bool:
        return self._inner.has_thread

    @property
    def last_metrics(self) -> Any:
        return self._inner.last_metrics

    def assistant(self) -> SerializedHelperProxy:
        return SerializedHelperProxy(self._inner.assistant(), self._gate)

    def stream_turn(self, *args: Any, **kwargs: Any):
        return self._inner.stream_turn(*args, **kwargs)

    async def finish_before_replan(self, stream: Any) -> None:
        await self._inner.finish_before_replan(stream)

    async def interrupt(self) -> None:
        await self._inner.interrupt()

    async def close(self) -> None:
        await self._inner.close()


def _render_surface_jpeg(header: str, body: str = "") -> bytes:
    img = Image.new("RGB", (640, 240), "white")
    draw = ImageDraw.Draw(img)
    draw.text((16, 16), header, fill="black")
    if body:
        draw.text((16, 56), body[:120], fill="black")
        if len(body) > 120:
            draw.text((16, 80), body[120:240], fill="black")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


class FakeDesktopSurface:
    """Simulated Hyprland + Write desktop surface for end-to-end Skydive drafting workflows."""

    def __init__(self, *, open_delay_s: float = 0.0) -> None:
        self.active_app = "terminal"
        self.write_buffer = ""
        self.opened_apps: list[str] = []
        self.typed_chunks: list[str] = []
        self._select_all = False
        self._seq = 1
        self._open_delay_s = open_delay_s
        self._pending_open: str | None = None

    def snapshot(self, *_args: Any, **_kwargs: Any) -> Snapshot:
        is_write = self.active_app == "Write"
        win = {
            "address": "0x200" if is_write else "0x100",
            "class": "omawrite" if is_write else "foot",
            "title": "Write" if is_write else "Terminal",
            "at": [0, 0],
            "size": [640, 240],
        }
        jpeg = _render_surface_jpeg(
            "Write (focused document)" if is_write else "Terminal", self.write_buffer if is_write else ""
        )
        meta: dict[str, Any] = {"password": False}
        if is_write:
            meta["focused"] = {"role": "text", "editable": True, "label": "Document"}
        frame = Frame(jpeg, 640, 240, perf_counter(), seq=self._seq, meta=meta)
        elements: dict[int, dict[str, Any]] = {}
        if is_write:
            elements[1] = {
                "n": 1,
                "role": "text",
                "label": self.write_buffer or "(empty document)",
                "x": 16,
                "y": 56,
                "w": 600,
                "h": 140,
                "focused": True,
                "editable": True,
            }
        return Snapshot(win, frame, ElementTable("sim", self._seq, 640, 240, elements), {})

    def windows(self) -> list[dict[str, Any]]:
        rows = [{"address": "0x100", "class": "foot", "title": "Terminal"}]
        if "Write" in self.opened_apps:
            rows.append({"address": "0x200", "class": "omawrite", "title": "Write"})
        return rows

    async def wait_for_change(self, before_seq: int, timeout_s: float = 0.45) -> Snapshot:
        del before_seq, timeout_s
        if self._pending_open is not None:
            pending, self._pending_open = self._pending_open, None
            if self._open_delay_s > 0:
                await asyncio.sleep(self._open_delay_s)
            self.active_app = pending
            if pending == "Write" and "Write" not in self.opened_apps:
                self.opened_apps.append("Write")
            self._seq += 1
        return self.snapshot()

    async def dispatch(self, cmd: Any, *args: Any) -> None:
        if cmd.verb == "open":
            target = str(cmd.args.get("text") or cmd.args.get("target") or "")
            if "write" in target.lower() or target == "Window 0x200":
                if self._open_delay_s > 0:
                    self._pending_open = "Write"
                    return
                self.active_app = "Write"
                if "Write" not in self.opened_apps:
                    self.opened_apps.append("Write")
            elif "terminal" in target.lower() or target == "Window 0x100":
                if self._open_delay_s > 0:
                    self._pending_open = "terminal"
                    return
                self.active_app = "terminal"
            self._seq += 1
            return
        self._seq += 1
        if cmd.verb == "press":
            keys = [str(k).lower() for k in (cmd.args.get("keys") or ())]
            if self.active_app == "Write" and keys in (["backspace"], ["delete"], ["del"]):
                self.write_buffer = ""
                self._select_all = False
            elif self.active_app == "Write" and set(keys) == {"control", "a"}:
                self._select_all = True
        elif cmd.verb == "type":
            text = str(cmd.args.get("text") or "")
            if self.active_app == "Write":
                if self._select_all:
                    self.write_buffer = text
                    self._select_all = False
                else:
                    self.write_buffer += text
                self.typed_chunks.append(text)


def shared_overlap_ms(ticks: list[dict[str, Any]], *, required_sources: set[str], min_helpers: int = 0) -> int:
    """Return max shared overlap interval (ms) across required sources and `min_helpers` helpers in one tick."""
    best = 0
    for tick in ticks:
        ok_spans = [s for s in tick.get("reads", []) if s.get("ok")]
        by_source = {s["source"]: s for s in ok_spans}
        if not required_sources <= by_source.keys():
            continue
        helpers = [s for s in ok_spans if str(s.get("source", "")).startswith("helper:")]
        if len(helpers) < min_helpers:
            continue
        group = [by_source[src] for src in required_sources] + helpers[:min_helpers]
        if len(group) < 2:
            # Single-item workflow has no multi-way overlap by definition.
            return 0
        overlap = min(s["end_ms"] for s in group) - max(s["start_ms"] for s in group)
        best = max(best, overlap)
    return best


def pairwise_max_concurrency(ticks: list[dict[str, Any]]) -> int:
    """Recompute peak simultaneous ok+active spans from recorded tick timestamps."""
    peak = 0
    for tick in ticks:
        events: list[tuple[int, int]] = []
        for span in tick.get("reads", []):
            start, end = span.get("start_ms"), span.get("end_ms")
            if isinstance(start, int) and isinstance(end, int):
                events.append((start, 1))
                events.append((end, -1))
        events.sort(key=lambda pair: (pair[0], pair[1]))
        cur = 0
        for _, delta in events:
            cur += delta
            peak = max(peak, cur)
    return peak


def _normalize_money(text: str) -> str:
    return text.lower().replace(",", "").replace("$", "")


def _build_read_scenario(scenario: str, gate: asyncio.Semaphore | None):
    keys = READ_TIERS[scenario]
    apps = [TimedFixtureApp(k, gate=gate) for k in keys]
    labels = ", ".join(APP_SPECS[k]["label"] for k in keys)
    asks = "; ".join(APP_SPECS[k]["ask"] for k in keys)
    req1 = (
        f"Hey Tandem, prep my launch briefing by reading {labels} in parallel right now. Reply concisely with: {asks}."
    )
    req2 = "Without checking any apps again, what time was Design crit on my calendar? Reply with HH:MM only."
    return apps, [req1, req2], keys


def _build_subagent_scenario(scenario: str):
    count = SUBAGENT_TIERS[scenario]
    opts = QUOTE_OPTIONS[:count]
    specs = "; ".join(opt.spec_text() for opt in opts)
    if count == 1:
        req1 = (
            f"Hey Tandem, delegate this single quote to a read-only subagent via consult: {specs}. "
            "Report the vendor name and exact total dollars."
        )
        req2 = "Without using any subagents again, how many seats were in Alpha's quote? Reply with the number only."
    else:
        req1 = (
            f"Hey Tandem, evaluate these {count} independent vendor quotes by launching one read-only subagent "
            f"(consult) per vendor in parallel in a single turn: {specs}. "
            "Report every vendor's exact total in dollars and name the cheapest vendor."
        )
        cheapest = min(opts, key=lambda o: o.total)
        req2 = (
            f"Actually disqualify {cheapest.name}. Without launching any subagents again, "
            "which remaining vendor is cheapest now and what was its exact total?"
        )
    return opts, [req1, req2]


def _build_mixed_scenario(gate: asyncio.Semaphore | None):
    keys = ("calendar", "email", "done", "t3", "signal")
    apps = [TimedFixtureApp(k, gate=gate) for k in keys]
    opts = QUOTE_OPTIONS[:3]  # Alpha=2616, Beta=2543 (cheapest), Gamma=2586 (2nd cheapest)
    specs = "; ".join(opt.spec_text() for opt in opts)
    req1 = (
        "Hey Tandem, prepare my Q2 launch note in Write. First, in one parallel turn, read today's calendar, "
        "recent email, open Done cards, T3 projects, and recent Signal messages, AND launch three parallel "
        f"read-only subagents (consult) to calculate each vendor total: {specs}. "
        "Once you have the receipts, open Write and type one plain comma-separated summary line (no pipes or semicolons) "
        "with: the Launch sync time, room, email blocker, Done card title, T3 project name, Signal badge pickup time, "
        "and the cheapest vendor name and exact dollar total."
    )
    req2 = (
        "Actually replace the cheapest vendor in Write with the second-cheapest vendor and its exact total, "
        "keeping the Launch sync time and room. Use Ctrl+A and type the updated line in Write. "
        "Do not re-read any apps or launch any subagents."
    )
    return apps, opts, [req1, req2], keys


def app_io_stats(apps: list[TimedFixtureApp]) -> tuple[int, int]:
    """Return `(all_overlap_ms, io_saved_ms)` across the first execution span of every fixture app."""
    first_spans = [a.spans[0] for a in apps if a.spans]
    if len(first_spans) < 2:
        return 0, 0
    all_overlap = max(0, round((min(end for _, end in first_spans) - max(start for start, _ in first_spans)) * 1000))
    total_dur = sum(end - start for start, end in first_spans)
    wall_span = max(end for _, end in first_spans) - min(start for start, _ in first_spans)
    io_saved = max(0, round((total_dur - wall_span) * 1000))
    return all_overlap, io_saved


def same_turn_sources(ticks: list[dict[str, Any]], *, required_sources: set[str], min_helpers: int = 0) -> bool:
    """True when one tick completed all required sources and at least `min_helpers` helpers."""
    for tick in ticks:
        ok_spans = [s for s in tick.get("reads", []) if s.get("ok")]
        sources = {s["source"] for s in ok_spans}
        helpers = [s for s in ok_spans if str(s.get("source", "")).startswith("helper:")]
        if required_sources <= sources and len(helpers) >= min_helpers:
            return True
    return False


def grade_read_run(scenario: str, traces: list[dict[str, Any]], apps: list[TimedFixtureApp]) -> dict[str, Any]:
    keys = READ_TIERS[scenario]
    first = traces[0].get("summary", "").lower()
    second = traces[-1].get("summary", "").lower()
    missing = [tok for k in keys for tok in APP_SPECS[k]["expect"] if tok not in first]
    turn2_reads = sum(len(t.get("reads", [])) for t in traces[-1]["ticks"])
    memory_ok = "10:15" in second and "14:30" not in second and turn2_reads == 0
    outcomes_ok = all(t["outcome"] == "done" for t in traces)
    correct = not missing and memory_ok and outcomes_ok
    ticks = [t for tr in traces for t in tr["ticks"]]
    workers = {t["worker_id"] for t in ticks}
    one_worker = len(workers) == 1 and None not in workers
    required = set(keys)
    overlap = shared_overlap_ms(traces[0]["ticks"], required_sources=required)
    io_overlap, io_saved = app_io_stats(apps)
    same_turn = same_turn_sources(traces[0]["ticks"], required_sources=required)
    peak = max((t["parallel_peak"] for t in ticks), default=0)
    return dict(
        correct=correct,
        missing=missing,
        memory_ok=memory_ok,
        turn2_reads=turn2_reads,
        one_worker=one_worker,
        same_turn_all=same_turn,
        overlap_ms=overlap,
        io_overlap_ms=io_overlap,
        io_saved_ms=io_saved,
        peak=peak,
        recomputed_peak=pairwise_max_concurrency(traces[0]["ticks"]),
        app_calls={a.key: a.calls for a in apps},
        passed=correct and one_worker and (len(keys) < 2 or (same_turn and io_saved > 0)),
    )


def grade_subagent_run(scenario: str, traces: list[dict[str, Any]], opts: tuple[QuoteOption, ...]) -> dict[str, Any]:
    first = _normalize_money(traces[0].get("summary", ""))
    second = _normalize_money(traces[-1].get("summary", ""))
    sorted_opts = sorted(opts, key=lambda o: o.total)
    cheapest = sorted_opts[0]
    missing = [f"{o.name}:{o.total}" for o in opts if str(o.total) not in first]
    if cheapest.name.lower() not in first:
        missing.append(f"winner:{cheapest.name}")
    turn1_helpers = len(traces[0].get("helpers", []))
    turn2_helpers = len(traces[-1].get("helpers", []))
    if len(opts) == 1:
        memory_ok = str(opts[0].seats) in second and turn2_helpers == 0
    else:
        runner_up = sorted_opts[1]
        memory_ok = runner_up.name.lower() in second and str(runner_up.total) in second and turn2_helpers == 0
    outcomes_ok = all(t["outcome"] == "done" for t in traces)
    correct = not missing and memory_ok and outcomes_ok
    ticks = [t for tr in traces for t in tr["ticks"]]
    workers = {t["worker_id"] for t in ticks}
    one_worker = len(workers) == 1 and None not in workers
    overlap = shared_overlap_ms(traces[0]["ticks"], required_sources=set(), min_helpers=len(opts))
    same_turn = same_turn_sources(traces[0]["ticks"], required_sources=set(), min_helpers=len(opts))
    peak = max((t["parallel_peak"] for t in ticks), default=0)
    all_helpers_ran = turn1_helpers >= len(opts)
    return dict(
        correct=correct,
        missing=missing,
        memory_ok=memory_ok,
        turn1_helpers=turn1_helpers,
        turn2_helpers=turn2_helpers,
        one_worker=one_worker,
        same_turn_all=same_turn,
        overlap_ms=overlap,
        peak=peak,
        recomputed_peak=pairwise_max_concurrency(traces[0]["ticks"]),
        passed=correct and one_worker and all_helpers_ran and (len(opts) < 2 or (same_turn and peak >= 2)),
    )


def grade_mixed_run(
    traces: list[dict[str, Any]],
    apps: list[TimedFixtureApp],
    opts: tuple[QuoteOption, ...],
    surface: FakeDesktopSurface,
    turn1_buffer: str,
) -> dict[str, Any]:
    buf1 = _normalize_money(turn1_buffer)
    buf2 = _normalize_money(surface.write_buffer)
    sorted_opts = sorted(opts, key=lambda o: o.total)
    cheapest, runner_up = sorted_opts[0], sorted_opts[1]
    expected_turn1 = (
        "14:30",
        "redwood",
        "webhook timeout",
        "finalize changelog",
        "aurora",
        "13:45",
        cheapest.name.lower(),
        str(cheapest.total),
    )
    missing_t1 = [tok for tok in expected_turn1 if tok not in buf1]
    missing_t2 = [tok for tok in ("14:30", "redwood", runner_up.name.lower(), str(runner_up.total)) if tok not in buf2]
    turn2_reads = sum(len(t.get("reads", [])) for t in traces[-1]["ticks"])
    turn2_helpers = len(traces[-1].get("helpers", []))
    turn1_helpers = len(traces[0].get("helpers", []))
    no_reread_t2 = turn2_reads == 0 and turn2_helpers == 0
    outcomes_ok = all(t["outcome"] == "done" for t in traces)
    correct = not missing_t1 and not missing_t2 and no_reread_t2 and outcomes_ok and "Write" in surface.opened_apps
    ticks = [t for tr in traces for t in tr["ticks"]]
    workers = {t["worker_id"] for t in ticks}
    one_worker = len(workers) == 1 and None not in workers
    overlap = shared_overlap_ms(
        traces[0]["ticks"],
        required_sources={"calendar", "email", "done", "t3", "signal"},
        min_helpers=len(opts),
    )
    same_turn = same_turn_sources(
        traces[0]["ticks"],
        required_sources={"calendar", "email", "done", "t3", "signal"},
        min_helpers=len(opts),
    )
    io_overlap, io_saved = app_io_stats(apps)
    peak = max((t["parallel_peak"] for t in ticks), default=0)
    return dict(
        correct=correct,
        missing_turn1=missing_t1,
        missing_turn2=missing_t2,
        no_reread_t2=no_reread_t2,
        turn1_helpers=turn1_helpers,
        turn2_helpers=turn2_helpers,
        turn2_reads=turn2_reads,
        one_worker=one_worker,
        same_turn_all=same_turn,
        overlap_ms=overlap,
        io_overlap_ms=io_overlap,
        io_saved_ms=io_saved,
        peak=peak,
        recomputed_peak=pairwise_max_concurrency(traces[0]["ticks"]),
        app_calls={a.key: a.calls for a in apps},
        passed=correct and one_worker and same_turn and turn1_helpers >= len(opts) and io_saved > 0 and peak >= 5,
    )


def _build_fork_context_scenario(gate: asyncio.Semaphore | None):
    keys = ("calendar", "email", "done", "t3")
    apps = [TimedFixtureApp(k, gate=gate) for k in keys]
    req1 = (
        "Hey Tandem, read today's calendar, recent email, open Done cards, and T3 projects in parallel right now, "
        "then briefly confirm you have them."
    )
    req2 = (
        "Without re-reading any apps, launch two parallel read-only subagents (consult) using brief questions that "
        "do NOT copy the earlier facts into the question text (your subagents fork this conversation and already "
        "see earlier turns): first ask a subagent which room Launch sync is in and what the email blocker is; "
        "second ask a subagent who owns the open Done card and what the active T3 project name is. "
        "Report both subagents' answers."
    )
    return apps, [req1, req2], keys


def grade_fork_context_run(traces: list[dict[str, Any]], apps: list[TimedFixtureApp]) -> dict[str, Any]:
    second = traces[-1].get("summary", "").lower()
    expected = ("redwood", "webhook timeout", "priya", "aurora")
    missing = [tok for tok in expected if tok not in second]
    turn2_reads = sum(
        1 for t in traces[-1]["ticks"] for s in t.get("reads", []) if not str(s.get("source", "")).startswith("helper:")
    )
    turn2_helpers = len(traces[-1].get("helpers", []))
    outcomes_ok = all(t["outcome"] == "done" for t in traces)
    correct = not missing and turn2_reads == 0 and turn2_helpers >= 2 and outcomes_ok
    ticks = [t for tr in traces for t in tr["ticks"]]
    workers = {t["worker_id"] for t in ticks}
    one_worker = len(workers) == 1 and None not in workers
    same_turn = same_turn_sources(traces[-1]["ticks"], required_sources=set(), min_helpers=2)
    overlap = shared_overlap_ms(traces[-1]["ticks"], required_sources=set(), min_helpers=2)
    peak = max((t["parallel_peak"] for t in traces[-1]["ticks"]), default=0)
    return dict(
        correct=correct,
        missing=missing,
        turn2_reads=turn2_reads,
        turn2_helpers=turn2_helpers,
        one_worker=one_worker,
        same_turn_all=same_turn,
        overlap_ms=overlap,
        peak=peak,
        app_calls={a.key: a.calls for a in apps},
        passed=correct and one_worker and same_turn and peak >= 2,
    )


async def run_fork_continue(planner: Any, route: str) -> dict[str, Any]:
    """Benchmark concurrent speculative Pi Durable branches, adopting the winner and continuing on it."""
    system_prompt = (
        "You are Tandem, a concise desktop planner. Follow instructions directly and answer briefly in plain text."
    )
    calls: list[dict[str, Any]] = []
    workers: set[str | None] = set()
    wall_start = perf_counter()
    try:
        # Turn 1: establish pre-fork session facts on the root conversation.
        t0 = perf_counter()
        _ = [
            line
            async for line in planner.stream_turn(
                "Session context: project codename is ORBIT-42 and vendor budget cap is $2,600. Reply READY.",
                system_prompt=system_prompt,
            )
        ]
        t1_ms = round((perf_counter() - t0) * 1000)
        m1 = planner.last_metrics
        workers.add(m1.worker_id)
        calls.append({**token_counts(m1), "elapsed_ms": t1_ms, "phase": "root"})

        # Fork two speculative branches concurrently from the root conversation.
        branch_win = planner.branch()
        branch_lose = planner.branch()

        async def run_branch(branch, prompt: str) -> tuple[str, int, int]:
            s = perf_counter()
            reply = await branch.ask(prompt)
            e = perf_counter()
            return reply, round((s - wall_start) * 1000), round((e - wall_start) * 1000)

        (win_reply, ws, we), (lose_reply, ls, le) = await asyncio.gather(
            run_branch(
                branch_win,
                "Speculative branch A (tag DECISION-BETA-77): compute Vendor Beta (12 seats * $34/mo * 6 mo + $95 setup). "
                "State whether it fits the session budget cap and include the exact dollar total and tag.",
            ),
            run_branch(
                branch_lose,
                "Speculative branch B (tag REJECTED-GAMMA-99): compute Vendor Gamma (18 seats * $24/mo * 6 mo + $198 setup). "
                "State whether it fits the session budget cap and include the exact dollar total and tag.",
            ),
        )
        fork_overlap_ms = max(0, min(we, le) - max(ws, ls))
        for label, branch in (("fork_win", branch_win), ("fork_lose", branch_lose)):
            workers.add(branch.last_metrics.worker_id)
            calls.append(
                {**token_counts(branch.last_metrics), "elapsed_ms": branch.last_metrics.turn_ms, "phase": label}
            )

        # Adopt the winning branch (Beta = $2543 <= $2600) and release the rejected sibling branch.
        t_adopt = perf_counter()
        await branch_win.adopt()
        adopt_ms = round((perf_counter() - t_adopt) * 1000)
        await branch_lose.close()

        # Continue directly on the adopted fork via normal stream_turn()!
        t2 = perf_counter()
        continued_lines = [
            line
            async for line in planner.stream_turn(
                "Continuing on the chosen branch: state the project codename, the adopted decision tag, "
                "and the exact adopted vendor total in dollars. Mention any other decision tags you see in this conversation, "
                "or write NONE if none.",
                system_prompt=system_prompt,
            )
        ]
        t2_ms = round((perf_counter() - t2) * 1000)
        m2 = planner.last_metrics
        workers.add(m2.worker_id)
        calls.append({**token_counts(m2), "elapsed_ms": t2_ms, "phase": "continued"})
    finally:
        await planner.close()

    wall_ms = round((perf_counter() - wall_start) * 1000)
    continued = _normalize_money(" ".join(continued_lines))
    missing = [tok for tok in ("orbit-42", "decision-beta-77", "2543") if tok not in continued]
    no_leak = "rejected-gamma-99" not in continued and "2790" not in continued
    one_worker = len(workers) == 1 and None not in workers
    correct = (
        not missing and no_leak and "2543" in _normalize_money(win_reply) and "2790" in _normalize_money(lose_reply)
    )
    rate_key = "pi" if route == "terra" else route
    costs = [estimate(rate_key, c) for c in calls]
    return {
        "study": "concurrency",
        "scenario": "fork-continue",
        "route": route,
        "mode": "fork-continue",
        "correct": correct,
        "missing": missing,
        "no_leak": no_leak,
        "one_worker": one_worker,
        "fork_overlap_ms": fork_overlap_ms,
        "adopt_ms": adopt_ms,
        "passed": correct and one_worker and fork_overlap_ms > 0,
        "wall_ms": wall_ms,
        "request_ms": [t1_ms, max(we - ws, le - ls), t2_ms],
        "planner_calls": 2,
        "helpers": 2,
        "helper_ms": [we - ws, le - ls],
        "usage": totals(calls),
        "base_usd": None if None in costs else round(sum(costs), 8),
    }


def _render_card_frame(title: str, body: str, seq: int, accent: tuple[int, int, int]) -> Frame:
    img = Image.new("RGB", (640, 320), (246, 247, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 640, 44), fill=accent)
    draw.text((16, 14), title, fill=(255, 255, 255))
    draw.rectangle((16, 62, 624, 300), fill=(255, 255, 255), outline=(190, 195, 205))
    draw.text((28, 84), body, fill=(20, 24, 32))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return Frame(buf.getvalue(), 640, 320, perf_counter(), seq=seq, label=title, meta={"password": False})


async def run_visual_history(planner: Any, route: str, *, image_history: int | None) -> dict[str, Any]:
    """Compare unlimited image retention vs capped image history on a 6-turn visual session."""
    system_prompt = (
        "You are Tandem, a visual desktop assistant. Read screenshots carefully and answer concisely in plain text."
    )
    f1 = _render_card_frame("Dashboard", "PROJECT CODE: KESTREL-81\nQ4 REVENUE: $48,200", 1, (32, 74, 135))
    f2 = _render_card_frame("Calendar", "10:30 Design Sync\nRoom: Maple\nHost: Dana", 2, (46, 125, 50))
    f3 = _render_card_frame("Email", "From: Priya Nair\nSubject: Shader export v4\nStatus: Approved", 3, (123, 31, 162))
    f4 = _render_card_frame("Files", "Current path:\n/home/will/renders/v4.exr\nSize: 184 MB", 4, (191, 54, 12))
    f5 = _render_card_frame("Write", "Draft notes — waiting for summary...", 5, (55, 71, 79))

    turns = [
        (f1, "Inspect this dashboard screenshot and remember its project code and revenue. Reply READY."),
        (f2, "Inspect this calendar screenshot and remember the meeting time. Reply READY."),
        (f3, "Inspect this email screenshot and remember the sender name and subject. Reply READY."),
        (f4, "Inspect this Files screenshot and remember the exact file path. Reply READY."),
        (f4, "The screen has not changed. What file path is currently shown? Reply briefly."),
        (
            f5,
            "Recall all four items from the earlier screenshots in one concise line: "
            "1) project code, 2) meeting time, 3) email sender, 4) file path.",
        ),
    ]
    calls: list[dict[str, Any]] = []
    workers: set[str | None] = set()
    replies: list[str] = []
    wall_start = perf_counter()
    try:
        for idx, (frame, prompt) in enumerate(turns, start=1):
            t0 = perf_counter()
            lines = [line async for line in planner.stream_turn(prompt, system_prompt=system_prompt, frame=frame)]
            dt = round((perf_counter() - t0) * 1000)
            m = planner.last_metrics
            workers.add(m.worker_id)
            replies.append(" ".join(lines))
            calls.append(
                {
                    "turn": idx,
                    **token_counts(m),
                    "images": m.images,
                    "sent_image": m.sent_image,
                    "elapsed_ms": dt,
                    "first_token_ms": m.first_token_ms,
                }
            )
    finally:
        await planner.close()

    wall_ms = round((perf_counter() - wall_start) * 1000)
    final = replies[-1].lower() if replies else ""
    expected = ("kestrel-81", "10:30", "priya", "/home/will/renders/v4.exr")
    missing = [tok for tok in expected if tok not in final]
    later_calls = calls[2:]  # Turns 3..6 are where image_history=2 evicts earlier images
    later_in = sum(c["input_tokens"] or 0 for c in later_calls)
    later_cached = sum(c["cached_tokens"] or 0 for c in later_calls)
    cache_pct_t3_t6 = round((later_cached / later_in) * 100, 1) if later_in else 0.0
    rate_key = "pi" if route == "terra" else route
    costs = [estimate(rate_key, c) for c in calls]
    return {
        "study": "concurrency",
        "scenario": "visual-history",
        "route": route,
        "mode": "images-all" if image_history is None else f"images-{image_history}",
        "image_history": "all" if image_history is None else image_history,
        "correct": not missing and "/home/will/renders/v4.exr" in (replies[4].lower() if len(replies) > 4 else ""),
        "missing": missing,
        "one_worker": len(workers) == 1 and None not in workers,
        "passed": not missing and len(workers) == 1 and None not in workers,
        "cache_pct_t3_t6": cache_pct_t3_t6,
        "per_turn": calls,
        "wall_ms": wall_ms,
        "planner_calls": len(calls),
        "usage": totals(calls),
        "base_usd": None if None in costs else round(sum(costs), 8),
    }


async def run_bg_compaction(planner: Any, route: str) -> dict[str, Any]:
    """Verify non-blocking Pi Durable background compaction live while turns keep running."""
    system_prompt = (
        "You are Tandem, a visual desktop assistant. Follow instructions directly and remember earlier facts."
    )
    f1 = _render_card_frame("Project Spec", "CODENAME: ANCHOR-94\nBUDGET CAP: $3,750\nROOM: CEDAR", 1, (30, 80, 140))
    f2 = _render_card_frame("Build Log", "Build #418 passed on desktop.\nLatency: 92 ms.", 2, (40, 110, 60))
    f3 = _render_card_frame("Notes", "Keep working through checklist items without pausing.", 3, (100, 60, 130))
    f4 = _render_card_frame("Editor", "Ready for final verification.", 4, (60, 70, 80))

    filler = "Context detail: " + " ".join(f"item-{i}=verified" for i in range(1, 70))
    turns = [
        (f1, f"Remember the screenshot facts (codename ANCHOR-94, budget $3,750, room Cedar). {filler}\nReply T1 OK."),
        (f2, f"Note the build log and continue. {filler}\nReply T2 OK."),
        (f3, f"Continue tracking progress. {filler}\nReply T3 OK."),
        (f3, f"Quick status check without waiting. {filler}\nReply T4 OK."),
        (f4, "Reply T5 OK."),
        (f4, "From your memory or compacted summary, state the project codename, budget cap, and room."),
    ]
    calls: list[dict[str, Any]] = []
    compaction_calls: list[dict[str, Any]] = []
    workers: set[str | None] = set()
    replies: list[str] = []
    bg_seen_active = False
    compacted_seen = False
    wall_start = perf_counter()
    try:
        for idx, (frame, prompt) in enumerate(turns, start=1):
            if idx == len(turns) and bg_seen_active and not compacted_seen:
                # Give an in-flight background summary a short beat before the final verification turn.
                await asyncio.sleep(2.5)
            t0 = perf_counter()
            lines = [line async for line in planner.stream_turn(prompt, system_prompt=system_prompt, frame=frame)]
            dt = round((perf_counter() - t0) * 1000)
            m = planner.last_metrics
            workers.add(m.worker_id)
            replies.append(" ".join(lines))
            bg_seen_active |= m.compaction_active
            compacted_seen |= m.compacted
            if m.compaction:
                compaction_calls.append(m.compaction)
            calls.append(
                {
                    "turn": idx,
                    **token_counts(m),
                    "images": m.images,
                    "compaction_active": m.compaction_active,
                    "compacted": m.compacted,
                    "compaction": m.compaction,
                    "elapsed_ms": dt,
                }
            )
    finally:
        await planner.close()

    wall_ms = round((perf_counter() - wall_start) * 1000)
    final = _normalize_money(replies[-1]) if replies else ""
    missing = [tok for tok in ("anchor-94", "3750", "cedar") if tok not in final]
    one_worker = len(workers) == 1 and None not in workers
    all_usage = [*calls, *compaction_calls]
    rate_key = "pi" if route == "terra" else route
    costs = [estimate(rate_key, c) for c in all_usage]
    return {
        "study": "concurrency",
        "scenario": "bg-compaction",
        "route": route,
        "mode": "bg-compaction",
        "correct": not missing,
        "missing": missing,
        "one_worker": one_worker,
        "bg_seen_active": bg_seen_active,
        "compacted_seen": compacted_seen,
        "compaction_events": len(compaction_calls),
        "passed": not missing and one_worker and (bg_seen_active or compacted_seen),
        "per_turn": calls,
        "wall_ms": wall_ms,
        "planner_calls": len(calls),
        "usage": totals(all_usage),
        "base_usd": None if None in costs else round(sum(costs), 8),
    }


async def run_speculative_open(
    planner: Any, route: str, *, speculative: bool, open_delay_s: float = 0.6
) -> dict[str, Any]:
    """Compare ContinuousLoop with and without speculative branching across a 600ms app-open wait."""
    surface = FakeDesktopSurface(open_delay_s=open_delay_s)
    t3_stub = T3Code()
    t3_stub.binary = None
    t3_stub.bridge = None
    t3_stub.http_url = None
    hub = NativeHub(t3_client=t3_stub, providers=[])
    watcher = Mock()
    watcher.stop = AsyncMock()
    watcher.focus_since = 0
    watcher.ready_for_text = AsyncMock(return_value=True)
    watcher.latest.side_effect = surface.snapshot
    watcher.refresh_now = AsyncMock(side_effect=surface.snapshot)
    watcher.windows.side_effect = surface.windows
    watcher.wait_for_change = AsyncMock(side_effect=surface.wait_for_change)

    async def confirm_write(summary: str) -> bool:
        raw = summary.split(" (", 1)[0].strip()
        cmd = parse_line(raw)
        if not isinstance(cmd, Command):
            return False
        if cmd.verb == "open":
            return True
        if surface.active_app != "Write":
            return False
        if cmd.verb == "type":
            return True
        if cmd.verb == "press":
            keys = {str(k).lower() for k in (cmd.args.get("keys") or ())}
            return keys in ({"control", "a"}, {"backspace"}, {"delete"})
        return False

    traces: list[dict[str, Any]] = []
    loop = ContinuousLoop(
        planner=planner,
        names={"write": "omawrite"},
        live=True,
        drive=True,
        stop=KillSwitch(),
        native_hub=hub,
        watcher=watcher,
        status=lambda _: None,
        on_trace=lambda _, trace: traces.append(trace),
        confirm=confirm_write,
        require_addressed_when_cold=False,
        speculative_branching=speculative,
    )
    requests = (
        'Open Write and type exactly: "Release v2.4 approved — $1,850 budget." Then reply done.',
        'Replace the entire document text in Write with: "Release v2.4 approved — $1,950 budget." '
        "Select all with ctrl+a, type the new line, and reply done.",
    )
    turn1_buf = ""
    wall_start = perf_counter()
    try:

        async def fake_active_window() -> dict[str, Any]:
            return surface.snapshot().window

        with (
            patch("tandem.continuous.execute_input", side_effect=surface.dispatch),
            patch("tandem.screen.active_window", side_effect=fake_active_window),
        ):
            await loop.submit_speech(requests[0], wait=True)
            turn1_buf = surface.write_buffer
            await loop.submit_speech(requests[1], wait=True)
    finally:
        await loop.stop_all()
    wall_ms = round((perf_counter() - wall_start) * 1000)

    ticks = [t for tr in traces for t in tr["ticks"]]
    helpers = [h for tr in traces for h in tr.get("helpers", [])]
    calls = [*ticks, *helpers, *(t["compaction"] for t in ticks if t.get("compaction"))]
    rate_key = "pi" if route == "terra" else route
    costs = [estimate(rate_key, c) for c in calls]
    t1_norm = _normalize_money(turn1_buf)
    t2_norm = _normalize_money(surface.write_buffer)
    correct = "release v2.4 approved" in t1_norm and "1850" in t1_norm and "1950" in t2_norm and "1850" not in t2_norm
    workers = {t.get("worker_id") for t in ticks if t.get("worker_id")}
    one_worker = len(workers) == 1
    adopted = [t["speculative"] for t in ticks if (t.get("speculative") or {}).get("status") == "adopted"]
    discarded = [t["speculative"] for t in ticks if (t.get("speculative") or {}).get("status") == "discarded"]
    return {
        "study": "concurrency",
        "scenario": "speculative-open",
        "route": route,
        "mode": "speculative" if speculative else "baseline",
        "open_delay_ms": round(open_delay_s * 1000),
        "correct": correct,
        "one_worker": one_worker,
        "adopted_count": len(adopted),
        "discarded_count": len(discarded),
        "speculative_events": [t["speculative"] for t in ticks if t.get("speculative")],
        "passed": correct and one_worker and (not speculative or len(adopted) >= 1),
        "wall_ms": wall_ms,
        "request_ms": [t["total_after_detection_ms"] for t in traces],
        "planner_calls": len(ticks),
        "usage": totals(calls),
        "base_usd": None if None in costs else round(sum(costs), 8),
    }


async def run_jev_branch_pick() -> dict[str, Any]:
    """Benchmark Jev 1.16 visual branch selection latency, accuracy, and cost vs 0 ms deterministic matching."""
    from freefall.decide.base import Question

    write_frame = _render_card_frame("Write", "Untitled document (cursor focused)", 1, (45, 75, 115))
    popup_frame = _render_card_frame("Notification — Error", "Disk quota warning\n[ OK ]", 2, (190, 40, 40))
    wrong_frame = _render_card_frame("Calculator", "0", 3, (50, 50, 55))
    cases = [
        ("write_ready", write_frame),
        ("popup_blocking", popup_frame),
        ("wrong_app", wrong_frame),
    ]
    q = Question(
        "branch_outcome",
        "choice",
        "We just ran `open Write`. Which outcome matches this screenshot?",
        options=("write_ready", "popup_blocking", "wrong_app"),
    )
    service = DecisionService(proxied=True)
    record: dict[str, Any] = {}
    decider = DesktopDecider(record, service)
    rows: list[dict[str, Any]] = []
    try:
        await service.start()
        for expected, frame in cases:
            t0 = perf_counter()
            (ans,) = await decider.decide([q], text="Expected app: Write", images=[frame])
            dt = round((perf_counter() - t0) * 1000)
            rows.append(
                {
                    "expected": expected,
                    "picked": ans.choice,
                    "probability": ans.probability,
                    "correct": ans.choice == expected,
                    "elapsed_ms": dt,
                }
            )
    finally:
        await service.close()
    costs = [c.get("reported_usd") for c in record.get("decision_calls", []) if c.get("reported_usd") is not None]
    return {
        "study": "concurrency",
        "scenario": "jev-branch-pick",
        "route": "jev-1.16",
        "mode": "visual-choice",
        "correct": all(r["correct"] for r in rows),
        "accuracy": f"{sum(r['correct'] for r in rows)}/{len(rows)}",
        "rows": rows,
        "median_ms": sorted(r["elapsed_ms"] for r in rows)[len(rows) // 2],
        "reported_usd": round(sum(costs), 8) if costs else None,
        "passed": all(r["correct"] for r in rows),
    }


async def run_scenario(
    planner: Any,
    route: str,
    scenario: str,
    *,
    serial: bool = False,
    helper_mode: str = "fork",
    image_history: int | None = None,
    speculative: bool = False,
) -> dict[str, Any]:
    if scenario == "fork-continue":
        return await run_fork_continue(planner, route)
    if scenario == "visual-history":
        return await run_visual_history(planner, route, image_history=image_history)
    if scenario == "bg-compaction":
        return await run_bg_compaction(planner, route)
    if scenario == "speculative-open":
        return await run_speculative_open(planner, route, speculative=speculative)
    if scenario == "jev-branch-pick":
        return await run_jev_branch_pick()
    gate = asyncio.Semaphore(1) if serial else None
    active_planner = SerializedPlannerProxy(planner, gate) if (serial and gate is not None) else planner
    surface = FakeDesktopSurface()
    apps: list[TimedFixtureApp] = []
    opts: tuple[QuoteOption, ...] = ()
    drive = scenario == "skydive-brief"

    if scenario in READ_TIERS:
        apps, requests, _ = _build_read_scenario(scenario, gate)
    elif scenario in SUBAGENT_TIERS:
        opts, requests = _build_subagent_scenario(scenario)
    elif scenario == "skydive-brief":
        apps, opts, requests, _ = _build_mixed_scenario(gate)
    elif scenario == "fork-context":
        apps, requests, _ = _build_fork_context_scenario(gate)
    else:
        raise ValueError(f"Unknown scenario: {scenario}")

    t3_stub = T3Code()
    t3_stub.binary = None
    t3_stub.bridge = None
    t3_stub.http_url = None
    hub = NativeHub(t3_client=t3_stub, providers=apps)
    watcher = Mock()
    watcher.stop = AsyncMock()
    watcher.focus_since = 0
    watcher.ready_for_text = AsyncMock(return_value=True)
    if drive:
        watcher.latest.side_effect = surface.snapshot
        watcher.refresh_now = AsyncMock(side_effect=surface.snapshot)
        watcher.windows.side_effect = surface.windows
        watcher.wait_for_change = AsyncMock(side_effect=lambda *_, **__: surface.snapshot())
    else:
        watcher.latest.return_value = None
        watcher.refresh_now = AsyncMock(return_value=None)
        watcher.windows.return_value = []
        watcher.wait_for_change = AsyncMock(return_value=None)

    async def confirm_write(summary: str) -> bool:
        if not drive or surface.active_app != "Write":
            return False
        raw = summary.split(" (", 1)[0].strip()
        cmd = parse_line(raw)
        if not isinstance(cmd, Command):
            return False
        if cmd.verb == "type":
            return True
        if cmd.verb == "press":
            keys = {str(k).lower() for k in (cmd.args.get("keys") or ())}
            return keys in ({"control", "a"}, {"backspace"}, {"delete"})
        return False

    traces: list[dict[str, Any]] = []
    loop = ContinuousLoop(
        planner=active_planner,
        names={},
        live=True,
        drive=drive,
        stop=KillSwitch(),
        native_hub=hub,
        watcher=watcher,
        status=lambda _: None,
        on_trace=lambda _, trace: traces.append(trace),
        confirm=confirm_write,
    )

    turn1_buffer = ""
    wall_start = perf_counter()
    try:
        if drive:

            async def fake_active_window() -> dict[str, Any]:
                return surface.snapshot().window

            with (
                patch("tandem.continuous.execute_input", side_effect=surface.dispatch),
                patch("tandem.screen.active_window", side_effect=fake_active_window),
            ):
                await loop.submit_speech(requests[0], wait=True)
                turn1_buffer = surface.write_buffer
                await loop.submit_speech(requests[1], wait=True)
        else:
            for req in requests:
                await loop.submit_speech(req, wait=True)
    finally:
        await loop.stop_all()
    wall_ms = round((perf_counter() - wall_start) * 1000)

    ticks = [t for tr in traces for t in tr["ticks"]]
    helpers = [h for tr in traces for h in tr.get("helpers", [])]
    calls = [*ticks, *helpers, *(t["compaction"] for t in ticks if t.get("compaction"))]
    rate_key = "pi" if route == "terra" else route
    costs = [estimate(rate_key, c) for c in calls]

    if scenario in READ_TIERS:
        grade = grade_read_run(scenario, traces, apps)
    elif scenario in SUBAGENT_TIERS:
        grade = grade_subagent_run(scenario, traces, opts)
    elif scenario == "fork-context":
        grade = grade_fork_context_run(traces, apps)
    else:
        grade = grade_mixed_run(traces, apps, opts, surface, turn1_buffer)

    mode = "serial" if serial else f"{helper_mode}-helpers"
    return {
        "study": "concurrency",
        "scenario": scenario,
        "route": route,
        "mode": mode,
        **grade,
        "wall_ms": wall_ms,
        "request_ms": [t["total_after_detection_ms"] for t in traces],
        "planner_calls": len(ticks),
        "helpers": len(helpers),
        "helper_ms": [h.get("elapsed_ms") for h in helpers],
        "usage": totals(calls),
        "base_usd": None if None in costs else round(sum(costs), 8),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planner", choices=sorted(set(MODELS) - {"scripted"}), required=True)
    parser.add_argument("--scenario", choices=ALL_SCENARIOS, required=True)
    parser.add_argument("--serial", action="store_true", help="Serialize fixture apps and helpers for comparison")
    parser.add_argument(
        "--helper-mode",
        choices=HELPER_MODES,
        default="fork",
        help="Subagent execution mode: fork (in-process Pi Durable fork), warm (in-process isolated), or cold (new Node process)",
    )
    parser.add_argument(
        "--image-history",
        default=None,
        help="Override image history ('all' for unlimited, or nonnegative integer)",
    )
    parser.add_argument(
        "--speculative",
        action="store_true",
        help="Enable speculative branching during app-open waits in ContinuousLoop",
    )
    args = parser.parse_args()
    if args.scenario == "jev-branch-pick":
        print(json.dumps(asyncio.run(run_jev_branch_pick())))
        return

    if args.image_history is not None:
        img_history = parse_image_history(args.image_history)
    elif args.scenario in ("visual-history", "bg-compaction", "speculative-open"):
        img_history = None
    elif args.scenario == "skydive-brief":
        img_history = 1
    else:
        img_history = 0

    compaction = None
    if args.scenario == "bg-compaction":
        if args.planner == "terra":
            # 272,000 contextWindow -> blocking=8,000, background=2,000, keepRecent=500
            compaction = {"reserveTokens": 264000, "backgroundTokens": 6000, "keepRecentTokens": 500}
        else:
            # 131,072 contextWindow -> blocking=7,072, background=2,072, keepRecent=500
            compaction = {"reserveTokens": 124000, "backgroundTokens": 5000, "keepRecentTokens": 500}

    with tempfile.TemporaryDirectory() as cwd:
        planner = create_planner(args.planner, cwd, image_history=img_history, compaction=compaction)
        if hasattr(planner, "helper_mode"):
            planner.helper_mode = args.helper_mode
        result = asyncio.run(
            run_scenario(
                planner,
                args.planner,
                args.scenario,
                serial=args.serial,
                helper_mode=args.helper_mode,
                image_history=img_history,
                speculative=args.speculative,
            )
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
