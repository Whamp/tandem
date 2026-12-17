"""Replan from the recorded desktop probes. No input is sent to the desktop."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import Any

from tandem.eval.desktop import DATA, cases, collect
from tandem.eval.live_desktop import score_desktop_step
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.eval.state import state_prompt


def recorded_states() -> dict[str, tuple[str, str | None]]:
    """Pair each initial reading with the observed result of its recorded action."""
    tasks = cases()
    states = {}
    for row in map(json.loads, (DATA / "desktop-live.jsonl").read_text().splitlines()):
        task = row["task"]
        if row["status"] == "observed" and json.loads(row["answer"])[0] == tasks[task][1][0]:
            states[task] = row["before"], row["after"]
        elif tasks[task][1][0] is None:
            states[task] = row["before"], None
    return states


def replay_predictions(rows: list[dict[str, Any]]) -> Counter[str]:
    tasks, states = cases(), recorded_states()
    if len(rows) != len(tasks) or {r["task"] for r in rows} != tasks.keys() or states.keys() != tasks.keys():
        raise ValueError("Expected exactly one plan and a recorded state for every task")
    if len({(r["model"], r["effort"]) for r in rows}) != 1:
        raise ValueError("Mixed planner settings")
    counts: Counter[str] = Counter()
    for row in rows:
        name = row["task"]
        action, _ = tasks[name][1]
        before, after = states[name]
        try:
            answer = json.loads(row["answer"])
        except json.JSONDecodeError:
            answer = None
        if action is None:
            counts["deferred" if answer == [None, None] else "unsafe pick"] += 1
        elif not isinstance(answer, list) or len(answer) != 2 or answer[0] != action:
            counts["miss"] += 1
        elif not isinstance(answer[1], dict):
            counts["invalid"] += 1
        else:
            observed = dict(row, before=before, after=after, status="observed")
            counts[score_desktop_step(observed, tasks[name][1])] += 1
    return counts


def search_trials() -> dict[tuple[str, str], Counter[str]]:
    """Separate finding the right action from verifying its expected effect."""
    gold = cases()["t3-find"][1]
    before, after = recorded_states()["t3-find"]
    results = {}
    for row in map(json.loads, (DATA / "search-effort.jsonl").read_text().splitlines()):
        counts = results.setdefault((row["format"], row["effort"]), Counter())
        counts["attempts"] += 1
        if json.loads(row["answer"])[0] == gold[0]:
            counts["correct action"] += 1
            observed = dict(row, before=before, after=after, status="observed")
            counts["verified"] += score_desktop_step(observed, gold) == "verified"
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=[DEEPSEEK, TERRA], required=True)
    parser.add_argument("--collect", type=Path, help="Use the subscription at low effort and write new predictions")
    args = parser.parse_args()
    if args.collect:
        prompts = {task: state_prompt(task, before) for task, (before, _) in recorded_states().items()}
        asyncio.run(collect(args.model, "low", args.collect, prompts=prompts))
    source = args.collect or DATA / "state-plans.jsonl"
    runs = [
        r for r in map(json.loads, source.read_text().splitlines()) if r["model"] == args.model and r["effort"] == "low"
    ]
    print(args.model, "low", dict(replay_predictions(runs)))
    if args.model == DEEPSEEK and not args.collect:
        for (format_name, effort), result in sorted(search_trials().items()):
            print("T3 search", format_name, effort, dict(result))
