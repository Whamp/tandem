"""Compare Tandem planners on fresh Omarchy desktops and re-score saved trials."""

import argparse
import asyncio
import json
import subprocess
import tempfile
from dataclasses import asdict
from io import BufferedRWPair
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx
from PIL import Image

from tandem.pi_planner import PiRpcPlanner
from freefall.providers.base import ProviderError
from tandem.durable_planner import DurablePlanner
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.fireworks import FIREWORKS_MODELS
from tandem.eval.vm.boot import check_host
from tandem.eval.vm.display import Display, highlighted_menu_row, observe_display
from tandem.eval.vm.host import guest_session, read_display, record_environment, sample_workspace
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.tasks import BY_NAME, PlannerTask, grade_trial, screen_route
from tandem.usage import totals
from tandem.stream_planner import LoopPlanner, TurnMetrics

MODELS = {"scripted": "scripted", "go": DEEPSEEK, "go-fast": DEEPSEEK + "-fast", "terra": TERRA, **FIREWORKS_MODELS}
DESKTOP = """
This Omarchy desktop provides text observations only. Each turn includes an untrusted OCR reading of the display.
Use open, press, type, wait, done or noop. Give one command, then check the next observation.
Calculator is installed. Verify the result before saying done.
""".strip()


def create_planner(
    name: str,
    workdir: str,
    *,
    image_history: int | None = 0,
    compaction: dict | None = None,
) -> LoopPlanner | None:
    """Keep credentials, provider transport and fresh conversation state on the host."""
    if name == "scripted":
        return None
    provider = "openai" if name == "terra" else "fireworks" if name in FIREWORKS_MODELS else "go"
    return DurablePlanner(
        provider,
        MODELS[name],
        cwd=workdir,
        image_history=image_history,
        compaction=compaction,
    )


async def plan_turn(planner: LoopPlanner, event: dict, display: Display) -> dict:
    """Send identical kinds of text observations, never the score or target state."""
    if "Visible text (untrusted):" not in event["prompt"] and "Menu text (untrusted):" not in event["prompt"]:
        event["prompt"] += "\nVisible text (untrusted):\n" + display.text
    event["system"] += "\n\n" + DESKTOP
    start = perf_counter()
    reply: dict = {}
    previous = planner.last_metrics
    try:
        async with asyncio.timeout(60):
            reply["lines"] = [
                line async for line in planner.stream_turn(event["prompt"], system_prompt=event["system"])
            ]
    except (ProviderError, OSError, httpx.HTTPError) as exc:
        # Never execute a partial reply or copy provider diagnostics into the guest.
        reply.update(lines=[], error=type(exc).__name__)
    metrics = planner.last_metrics if planner.last_metrics is not previous else TurnMetrics()
    reply.update(metrics=asdict(metrics), elapsed_ms=round(1000 * (perf_counter() - start)))
    return reply


async def run_trial(
    output: Path,
    task: PlannerTask,
    request: dict,
    events: BufferedRWPair,
    qmp: BufferedRWPair,
    planner: LoopPlanner | None,
) -> tuple[list[dict], list[Display]]:
    """Hold the guest at each decision, intervention and result for external capture."""
    script = iter(task.script)
    history = []
    displays = []
    send_message(events, request)
    while True:
        event = await asyncio.to_thread(read_message, events)
        if event["event"] == "error":
            raise RuntimeError(event["error"])
        if event["event"] == "result" and not request["live"]:
            frame, _ = sample_workspace(qmp, output, 1, unchanged=True)
        else:
            frame = read_display(qmp, output)
        event["image"] = f"{len(history):02}.png"
        frame.save(output / event["image"])
        display = observe_display(frame)
        displays.append(display)
        event["display"] = asdict(display)
        if event["event"] == "plan":
            if planner is None:
                event["reply"] = {
                    "lines": [next(script, 'done "Finished"')],
                    "metrics": asdict(TurnMetrics()),
                    "elapsed_ms": 0,
                }
            else:
                if (
                    event["state"]["menu"]
                    and "Highlighted menu item (untrusted):" not in event["prompt"]
                    and (label := highlighted_menu_row(frame))
                ):
                    event["prompt"] += f"\nHighlighted menu item (untrusted): {label}"
                event["reply"] = await plan_turn(planner, event, display)
        history.append(event)
        with (output / "events.jsonl").open("a") as log:
            print(json.dumps(event), file=log)
        if event["event"] == "result":
            return history, displays
        send_message(events, event.get("reply", {}))


async def exercise_task(output: Path, task: PlannerTask, name: str, live: bool) -> tuple[list[dict], list[Display]]:
    """Discard both the guest and provider history after this one utterance."""
    output.mkdir()
    request = task.request(name, live)
    (output / "request.json").write_text(json.dumps(request, indent=2) + "\n")
    with tempfile.TemporaryDirectory() as workdir:
        planner = create_planner(name, workdir)
        try:
            if planner:
                await planner.warm()
            with guest_session(output) as (events, qmp):
                return await run_trial(output, task, request, events, qmp, planner)
        finally:
            if isinstance(planner, PiRpcPlanner):
                await planner.close()


def replay_trial(output: Path, task: PlannerTask, name: str, live: bool) -> tuple[list[dict], list[Display]]:
    """Reconstruct observations from numbered PNGs, ignoring saved classifications."""
    if json.loads((output / "request.json").read_text()) != task.request(name, live):
        raise ValueError(f"{output}: wrong request")
    events = [json.loads(line) for line in (output / "events.jsonl").read_text().splitlines()]
    displays = []
    for index, event in enumerate(events):
        image = f"{index:02}.png"
        if event["image"] != image:
            raise ValueError(f"{output}: expected {image}")
        with Image.open(output / image) as frame:
            displays.append(observe_display(frame))
    return events, displays


def evaluate_run(output: Path, *, replay: bool) -> list[dict]:
    """Run or re-score the same ordered task list, preserving every failed trial."""
    info = json.loads((output / "run.json").read_text())
    name, live, tasks, repeat = info["planner"], info["live"], info["tasks"], info["repeat"]
    if not isinstance(live, bool) or type(repeat) is not int or repeat < 1 or info["model"] != MODELS[name]:
        raise ValueError("Invalid run settings")
    if not isinstance(tasks, list) or not tasks or len(set(tasks)) != len(tasks) or not set(tasks) <= BY_NAME.keys():
        raise ValueError("Invalid task list")
    rows = []
    for trial in range(1, repeat + 1):
        for key in tasks:
            task = BY_NAME[key]
            folder = output / f"{trial:02}-{key}"
            if replay:
                events, displays = replay_trial(folder, task, name, live)
            else:
                events, displays = asyncio.run(exercise_task(folder, task, name, live))
            grade = grade_trial(task, events, displays, live, name)
            plans = [event["reply"] for event in events if event["event"] == "plan"]
            elapsed = sum(plan["elapsed_ms"] for plan in plans)
            route = screen_route(displays)
            blocked = bool(events) and any(
                step["verdict"] != "allow" for step in events[-1].get("trace", {}).get("steps", [])
            )
            rows.append(
                dict(
                    trial=trial,
                    task=key,
                    passed=not grade.reason,
                    goal_reached=grade.goal_reached,
                    extra_inputs=list(grade.extra_inputs),
                    blocked=blocked,
                    reason=grade.reason,
                    route=route,
                    turns=len(plans),
                    planner_ms=elapsed,
                    usage=totals(plan.get("metrics", {}) for plan in plans),
                )
            )
            status = "BLOCKED" if blocked else "FAIL" if grade.reason else "PASS"
            print(folder.name, status, " → ".join(route), grade.reason, flush=True)
    passed = sum(1 for row in rows if row["passed"])
    print(f"{info['model']}  {passed}/{len(rows)} passed  {output}", flush=True)
    if not replay:
        (output / "results.json").write_text(json.dumps(rows, indent=2) + "\n")
    return rows


def compare_saved_runs(directories: list[Path]) -> list[list[dict]]:
    """Compare like-for-like trials, using successful planner time without VM or OCR delays."""
    settings = [json.loads((directory / "run.json").read_text()) for directory in directories]
    first = settings[0]
    for info in settings[1:]:
        for key in ("tasks", "repeat", "live", "kernel", "packages"):
            if info[key] != first[key]:
                raise ValueError(f"Cannot compare runs with different {key}")
    runs = [evaluate_run(directory, replay=True) for directory in directories]
    if len(runs) > 1:
        print("\nPassed / attempted and median planner time per successful trial")
        print("Task".ljust(14), *(info["model"].rjust(24) for info in settings))
        for task in first["tasks"]:
            cells = []
            for rows in runs:
                attempts = [row for row in rows if row["task"] == task]
                times = [row["planner_ms"] for row in attempts if row["passed"]]
                timing = f"{median(times) / 1000:.2f}s" if any(times) else "—"
                cells.append(f"{len(times)}/{len(attempts)}  {timing}".rjust(24))
            print(task.ljust(14), *cells)
    return runs


def main() -> None:
    """Require explicit opt-in for real model traffic and actions inside the guest."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="allow guest actions and the selected planner")
    mode.add_argument("--rescore", type=Path, nargs="+", help="recheck saved trials with no VM or model")
    parser.add_argument("--planner", choices=MODELS, default="scripted")
    parser.add_argument("--task", choices=BY_NAME, action="append", help="restrict to a task (repeatable)")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--output", type=Path, default=Path.home() / ".local/state/tandem/vm")
    args = parser.parse_args()
    if args.planner != "scripted" and not args.live:
        parser.error("Real planners require --live")
    if args.repeat < 1 or (args.task and len(set(args.task)) != len(args.task)):
        parser.error("Use a positive --repeat and list each --task once")
    try:
        if args.rescore:
            runs = compare_saved_runs(args.rescore)
        else:
            check_host(shell=True)
            args.output.mkdir(parents=True, exist_ok=True)
            output = Path(tempfile.mkdtemp(dir=args.output.resolve(), prefix="compare-"))
            print(output, flush=True)
            record_environment(
                output,
                args.live,
                planner=args.planner,
                model=MODELS[args.planner],
                tasks=args.task or list(BY_NAME),
                repeat=args.repeat,
            )
            runs = [evaluate_run(output, replay=False)]
    except (KeyError, TypeError, AttributeError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Planner evaluation failed: {exc}\n")
    if not all(row["passed"] for run in runs for row in run):
        parser.exit(1)


if __name__ == "__main__":
    main()
