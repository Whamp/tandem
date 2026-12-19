"""Plan a short desktop workflow once and verify each step before continuing."""

import argparse
import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from time import perf_counter
from typing import Any

from tandem.eval.desktop import DATA, collect
from tandem.eval.live_desktop import execute_desktop_step
from tandem.eval.planner import EFFORTS
from tandem.eval.state import FIELDS, TASKS, WORKFLOWS, valid_state_plan
from tandem.eval.traces import recording
from tandem.fireworks import FIREWORKS


def workflow_prompt(task: str, before: dict[str, str]) -> str:
    app, actions, goal = TASKS[task]
    return (
        f"App: {app}. Task: {goal}\nObserved properties: {json.dumps(before)}. "
        "Closed or hidden describes current visibility, not availability.\n"
        f"Action vocabulary across screens: {json.dumps(actions)}\n"
        f"Measurable properties and their formats: {json.dumps(FIELDS[app])}\n"
        "Return only a JSON array of [exact action, {property: new value}] pairs in order. "
        "Each action must change one measured property. Preserve all other properties. "
        "Include steps to reveal hidden controls. Return [] if ambiguous or impossible."
    )


def parse_workflow(task: str, raw: str) -> list | None:
    """Normalize capitalization of menu predictions only. Keep the exact action."""
    try:
        actions = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(actions, list):
        return None
    app, controls, _ = TASKS[task]
    if app == "Omarchy menu":
        names = {name.casefold(): name for name in [*controls, "root"]}
        for step in actions:
            match step:
                case [_, {"menu": str(name)}]:
                    step[1]["menu"] = names.get(name.casefold(), name)
    return actions


def run_workflow(
    plan: dict[str, Any],
    observe: Callable[[], dict[str, str]],
    *,
    dispatch: Callable[[str], bool] | None = None,
    wait: Callable[[], dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute one saved plan. Check the whole measured state after each press."""
    task = plan["task"]
    before = WORKFLOWS[task]["start"]
    with recording("workflow", prompt=workflow_prompt(task, before)) as trace:
        trace["run"] = dict(plan, steps=[])
        run = execute_sequence(trace["run"], before, observe, dispatch, wait)
        trace.update(run=run, verified=workflow_verified(run))
        return run


def execute_sequence(
    plan: dict[str, Any],
    before: dict[str, str],
    observe: Callable[[], dict[str, str]],
    dispatch: Callable[[str], bool] | None,
    wait: Callable[[], dict[str, str]] | None,
) -> dict[str, Any]:
    """Start from the most recent reading, including when resuming a workflow."""
    task = plan["task"]
    steps = plan["steps"]
    actions = parse_workflow(task, plan["answer"])
    if not actions:
        return dict(plan, status="deferred" if actions == [] else "invalid")
    # Check the full sequence for malformed predictions before the first press.
    projected = before
    for action in actions:
        if not valid_state_plan(task, projected, action):
            return dict(plan, status="invalid")
        projected = projected | action[1]
    if dispatch is None or wait is None:
        return dict(plan, status="dry-run")
    for action in actions:
        row = dict(task=task, before=before, answer=json.dumps(action))
        steps.append(row)
        step = execute_desktop_step(row, observe, dispatch, wait, perf_counter())
        steps[-1] = step
        if step["status"] != "observed":
            return dict(plan, status=step["status"])
        if not step["confirmed"]:
            return dict(plan, status="unconfirmed")
        if step["after"] != before | action[1]:
            return dict(plan, status="unexpected change")
        before = step["after"]
    return dict(plan, status="completed")


def workflow_verified(run: dict[str, Any]) -> bool:
    """Recompute every checkpoint independently, including the route back to the start."""
    task = run["task"]
    spec = WORKFLOWS[task]
    if run["status"] != "completed" or len(run["steps"]) != len(spec["changes"]):
        return False
    actions = parse_workflow(task, run["answer"])
    if not actions or len(actions) != len(run["steps"]):
        return False
    before = spec["start"]
    for action, step, change in zip(actions, run["steps"], spec["changes"], strict=True):
        if step["status"] != "observed" or step["before"] != before or json.loads(step["answer"]) != action:
            return False
        if not valid_state_plan(task, before, action) or action[1] != change or step["after"] != before | change:
            return False
        before = step["after"]
    return True


def matches_recorded_workflow(plan: dict[str, Any]) -> bool:
    """Compare a new plan with successful recorded steps without dispatching it."""
    for run in map(json.loads, (DATA / "workflow-runs.jsonl").read_text().splitlines()):
        if run["task"] == plan["task"] and "fault" not in run and workflow_verified(run):
            return workflow_verified(dict(run, answer=plan["answer"]))
    raise ValueError(f"No successful recording for {plan['task']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=EFFORTS, required=True)
    parser.add_argument("--collect", type=Path, help="Request new low-effort plans without executing them")
    args = parser.parse_args()
    if args.collect:
        prompts = {task: workflow_prompt(task, spec["start"]) for task, spec in WORKFLOWS.items()}
        asyncio.run(collect(args.model, "low", args.collect, prompts=prompts))
    if args.collect or args.model == FIREWORKS:
        source = args.collect or DATA / "fireworks-workflows.jsonl"
        for plan in map(json.loads, source.read_text().splitlines()):
            print(plan["task"], "matched" if matches_recorded_workflow(plan) else "different")
    else:
        for run in map(json.loads, (DATA / "workflow-runs.jsonl").read_text().splitlines()):
            if run["model"] == args.model:
                print(
                    run["task"],
                    run.get("fault", ""),
                    run["status"],
                    "verified" if workflow_verified(run) else "stopped",
                )
