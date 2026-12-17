"""Give a planner one chance to resume a stopped workflow from fresh evidence."""

import json
from collections.abc import Callable
from time import perf_counter
from typing import Any

from tandem.eval.desktop import DATA
from tandem.eval.state import WORKFLOWS, valid_state_plan
from tandem.eval.traces import recording
from tandem.eval.workflows import execute_sequence, parse_workflow, workflow_prompt

# The lab substitutes the second action. Scoring uses the actual detour and
# shortest remaining route. Neither the substitution nor this key goes to the model.
DETOURS = {
    "year-forward": (
        "Next day",
        {"day": "2027-01-02"},
        [
            ["Previous day", {"day": "2027-01-01"}],
            ["Previous day", {"day": "2026-12-31"}],
        ],
    ),
    "year-back": (
        "Previous day",
        {"day": "2026-12-31"},
        [
            ["Next day", {"day": "2027-01-01"}],
            ["Next day", {"day": "2027-01-02"}],
        ],
    ),
    "menu-tour": (
        "System",
        {"menu": "System"},
        [
            ["Back", {"menu": "root"}],
            ["System", {"menu": "System"}],
        ],
    ),
    "archive-return": (
        "Dismiss menu",
        {"messages_view": "conversations"},
        [
            ["Main menu", {"messages_view": "navigation"}],
            ["Archived", {"messages_view": "archive"}],
            ["Done", {"messages_view": "conversations"}],
        ],
    ),
}


def recovery_prompt(run: dict[str, Any]) -> str:
    history = [
        {"requested": json.loads(step["answer"]), "observed": step["after"], "confirmed": step["confirmed"]}
        for step in run["steps"]
    ]
    return (
        workflow_prompt(run["task"], run["steps"][-1]["after"])
        + f"\nOriginal state: {json.dumps(run['steps'][0]['before'])}."
        + f"\nAttempts in order: {json.dumps(history)}."
        + "\nThe last action had an unexpected result. Resume from the current observation. "
        "Return only the remaining steps in the same JSON format. Keep completed goals, "
        "restore lost prerequisites if needed, and take the shortest route that meets the original request."
    )


def changed_state(run: dict[str, Any]) -> dict[str, str] | None:
    """Recover only when the intended property changed to a different recognized value."""
    if run["status"] != "unconfirmed":
        return None
    last = run["steps"][-1]
    before, after = last["before"], last["after"]
    action, prediction = json.loads(last["answer"])
    field = next(iter(prediction))
    if not after or field not in after:
        return None
    actual = {field: after[field]}
    if after != before | actual or not valid_state_plan(run["task"], before, [action, actual]):
        return None
    return after


def run_recovery(
    plan: dict[str, Any],
    observe: Callable[[], dict[str, str]],
    replan: Callable[[str], dict[str, Any]],
    *,
    dispatch: Callable[[str], bool] | None = None,
    wait: Callable[[], dict[str, str]] | None = None,
    injected: str | None = None,
) -> dict[str, Any]:
    """Use the same guarded execution path before and after the interruption."""
    task = plan["task"]
    start = WORKFLOWS[task]["start"]
    with recording("recovery", task=task, injected=injected, original_prompt=workflow_prompt(task, start)) as trace:
        trace["initial"] = dict(plan, steps=[])
        initial = execute_sequence(trace["initial"], start, observe, dispatch, wait)
        trace["initial"] = initial
        current = changed_state(initial)
        if current is None:
            return trace
        trace["recheck"] = observe()
        if trace["recheck"] != current:
            return trace
        trace["prompt"] = recovery_prompt(initial)
        sent = perf_counter()
        repair = dict(replan(trace["prompt"]), task=task)
        repair["ms"] = round(1000 * (perf_counter() - sent), 1)
        trace["repair"] = dict(repair, steps=[])
        trace["repair"] = execute_sequence(trace["repair"], current, observe, dispatch, wait)
        trace["verified"] = recovery_verified(trace)
        return trace


def recovery_verified(trace: dict[str, Any]) -> bool:
    """Rescore observed transitions without trusting stored success flags."""
    task = trace["task"]
    first, repair = trace["initial"], trace.get("repair")
    if task not in DETOURS or not repair or repair["status"] != "completed":
        return False
    injected, detour, route = DETOURS[task]
    if trace["injected"] != injected or trace.get("recheck") != detour:
        return False
    if first["status"] != "unconfirmed" or len(first["steps"]) != 2:
        return False
    spec = WORKFLOWS[task]
    initial = parse_workflow(task, first["answer"])
    if not initial or [step[1] for step in initial] != spec["changes"]:
        return False
    if parse_workflow(task, repair["answer"]) != route or len(repair["steps"]) != len(route):
        return False
    before = spec["start"]
    steps = first["steps"] + repair["steps"]
    for i, (step, action) in enumerate(zip(steps, initial[:2] + route, strict=True)):
        if step["status"] != "observed" or step["before"] != before or json.loads(step["answer"]) != action:
            return False
        expected = detour if i == 1 else before | action[1]
        if step["after"] != expected:
            return False
        before = expected
    return True


if __name__ == "__main__":
    for trial in map(json.loads, (DATA / "recovery.jsonl").read_text().splitlines()):
        initial = trial["initial"]
        source = trial.get("repair", {}).get("source", "fresh")
        print(
            initial["model"],
            initial["effort"],
            trial["task"],
            source,
            "verified" if recovery_verified(trial) else "stopped",
        )
