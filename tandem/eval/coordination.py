"""Run the real planner against synthetic, independently timed calendar and email reads."""

import argparse
import asyncio
import json
import tempfile
from time import perf_counter
from unittest.mock import AsyncMock, Mock

from freefall.safety.killswitch import KillSwitch
from tandem.continuous import ContinuousLoop
from tandem.eval.vision_cost import estimate
from tandem.eval.vm.compare import MODELS, create_planner
from tandem.native_apps import CalendarProvider, EmailProvider
from tandem.native_hub import NativeHub
from tandem.usage import totals


class FixtureApp:
    """No live adapter or desktop is attached. Grade actual overlap outside the planner."""

    def __init__(self, provider, command, value):
        self.name = provider.name
        self.aliases = provider.aliases
        self.summary = provider.summary
        self.help_text = provider.help_text
        self.command = command
        self.value = value
        self.spans = []

    def available(self):
        return True

    def begin_request(self):
        pass

    async def close(self):
        pass

    def confirmation(self, text):
        return None

    async def execute(self, text, stop):
        if text != self.command:
            raise ValueError("Unsupported fixture operation")
        start = perf_counter()
        await asyncio.sleep(0.35)
        self.spans.append((start, perf_counter()))
        return self.value


def overlap_ms(ticks, *, helper):
    """Require successful work on the same turn with an actual shared interval."""
    best = 0
    for tick in ticks:
        spans = {span["source"]: span for span in tick["reads"] if span.get("ok")}
        if not {"calendar", "email"} <= spans.keys():
            continue
        reads = [spans["calendar"], spans["email"]]
        groups = [reads + [span] for name, span in spans.items() if name.startswith("helper:")] if helper else [reads]
        for group in groups:
            best = max(best, min(s["end_ms"] for s in group) - max(s["start_ms"] for s in group))
    return best


async def run(planner, route, *, helper=False, long=False):
    calendar = FixtureApp(CalendarProvider, "calendar today", {"Creative review": "14:30", "Crit": "09:15"})
    email = FixtureApp(
        EmailProvider, "email recent", {"subject": "Creative review", "from": "Morgan", "room": "Juniper"}
    )
    hub = NativeHub(providers=[calendar, email])
    hub.t3.projects.clear()
    hub.t3.threads.clear()
    watcher = Mock()
    watcher.stop = AsyncMock()
    watcher.latest.return_value = None
    watcher.refresh_now = AsyncMock(return_value=None)
    traces = []
    loop = ContinuousLoop(
        planner=planner,
        names={},
        live=True,
        drive=False,
        stop=KillSwitch(),
        native_hub=hub,
        watcher=watcher,
        status=lambda _: None,
        on_trace=lambda _, trace: traces.append(trace),
        confirm=AsyncMock(return_value=False),
    )
    requests = [
        "Hey Tandem, check today's calendar and the most recent email. Tell me only the start time in HH:MM and room for Creative review.",
        "Actually, what time was the other meeting? Just HH:MM. Use what you already found.",
    ]
    if helper:
        requests[0] += (
            " Also ask a read-only subagent to compute 19 times 34 independently while reading both apps. Include its answer."
        )
    revisions = []
    if long:
        # Keep editing while a prior fact falls outside even the recovery log.
        for color in ("amber", "violet", "blue", "teal", "green", "gold"):
            for region in ("top left", "bottom left", "top right", "bottom right"):
                revisions.append(
                    f"Update our four-panel shader brief. Set {region} to {color}. "
                    "Only reply with the changed position and color. No computer input."
                )
        requests[1:1] = revisions
    try:
        for text in requests:
            await loop.submit_speech(text, wait=True)
    finally:
        await loop.stop_all()
    ticks = [t for trace in traces for t in trace["ticks"]]
    helpers = [h for trace in traces for h in trace.get("helpers", [])]
    calls = [*ticks, *helpers, *(t["compaction"] for t in ticks if t.get("compaction"))]
    costs = [estimate("pi" if route == "terra" else route, t) for t in calls]
    workers = {t["worker_id"] for t in ticks}
    overlap = 0
    if len(calendar.spans) == len(email.spans) == 1:
        a, b = calendar.spans[0], email.spans[0]
        overlap = max(0, round((min(a[1], b[1]) - max(a[0], b[0])) * 1000))
    first, second = [t.get("summary", "").lower() for t in (traces[0], traces[-1])]
    edits_ok = all(
        all(
            part in t.get("summary", "").lower().replace("-", " ")
            for part in r.split("Set ")[1].split(".")[0].split(" to ")
        )
        for t, r in zip(traces[1:-1], revisions, strict=True)
    )
    correct = (
        edits_ok
        and "14:30" in first
        and "juniper" in first
        and "09:15" not in first
        and "09:15" in second
        and "14:30" not in second
        and all(t["outcome"] == "done" for t in traces)
        and (not helper or ("646" in first and bool(helpers)))
    )
    one_worker = len(workers) == 1 and None not in workers
    shared = overlap_ms(traces[0]["ticks"], helper=helper)
    return dict(
        route=route,
        revisions=len(revisions),
        helper=helper,
        passed=correct and one_worker and overlap > 0 and shared > 0,
        correct=correct,
        one_worker=one_worker,
        overlap_ms=overlap,
        shared_ms=shared,
        peak=max((t["parallel_peak"] for t in ticks), default=0),
        request_ms=[t["total_after_detection_ms"] for t in traces],
        calls=len(ticks),
        helpers=len(helpers),
        usage=totals(calls),
        base_usd=None if None in costs else round(sum(costs), 8),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planner", choices=sorted(set(MODELS) - {"scripted"}), required=True)
    parser.add_argument("--helper", action="store_true")
    parser.add_argument("--long", action="store_true", help="Insert 24 revisions before the follow-up")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as cwd:
        planner = create_planner(args.planner, cwd, image_history=1)
        result = asyncio.run(run(planner, args.planner, helper=args.helper, long=args.long))
    print(json.dumps(result))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
