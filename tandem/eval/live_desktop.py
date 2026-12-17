"""Plan from an observed starting state and check the result of one desktop action."""

import json
from collections.abc import Callable
from statistics import median
from time import perf_counter
from typing import Any

from tandem.eval.desktop import DATA
from tandem.eval.state import Observation, observed_properties, state_confirmed, state_prompt, valid_state_plan
from tandem.eval.traces import recording

# Frozen free-text baseline for the original study.
# The planner knows the sensor's format, but gets no list of possible answers.
DESKTOP_FORMATS = {
    "T3 Code": "Give the component that becomes visible, using one noun for a drawer or '<scope> search' for search.",
    "Google Messages": "Give one exact menu item label or the purpose of a new input field as a single noun.",
    "Google Calendar": "Give the displayed date in the format 'Weekday, Month D'.",
    "Chromium": "Give the internal chrome:// URL, including the trailing slash.",
    "Omarchy menu": "Give the exact label of one relevant item in the submenu.",
    "Omarchy Apps": "Give the exact focused app name, including its edition if specified.",
    "Quickshell": "Give the name of the panel or history shown, in one or two words.",
}

# A sensor emits a state only after checking its defining evidence. Keep the
# prediction separate from the task oracle: a valid prediction can be off task.
DESKTOP_READINGS = {
    "Wednesday, December 16": ("Wednesday, December 16",),
    "Thursday, December 17": ("Thursday, December 17",),
    "chrome://history/": ("chrome://history/",),
    "chrome://downloads/": ("chrome://downloads/",),
    "terminal visible": ("terminal",),
    "search scoped to current thread": ("thread search",),
    "recipient field visible": ("recipient",),
    "Archived and Spam & blocked visible": ("Archived", "Spam & blocked"),
    "Theme, Background and Font visible": ("Theme", "Background", "Font"),
    "About, Lock and Logout visible": ("About", "Lock", "Logout"),
    "Xournal++ focused": ("Xournal++",),
    "T3 Code (Nightly) focused": ("T3 Code (Nightly)",),
    "OUTPUT and INPUT visible": ("Audio",),
    "notification history visible": ("notification history",),
}


def desktop_prompt(task: str, before: str) -> str:
    for app, suite in json.loads((DATA / "desktop.json").read_text()).items():
        for name, goal, _, _ in suite["cases"]:
            if name == task:
                return (
                    f"App: {app}. Observation: {before}. Task: {goal}\n"
                    f"Action vocabulary: {json.dumps(suite['actions'])}\n"
                    "Return only a JSON pair [exact action, expected new reading] or [null,null] "
                    "if ambiguous or unavailable. Predict the reading after the action. " + DESKTOP_FORMATS[app]
                )
    raise KeyError(task)


def confirms_desktop_prediction(before: str, after: str, prediction: str) -> bool:
    """Only a new, recognized reading can confirm the prediction, even without a task oracle."""
    readings = DESKTOP_READINGS.get(after, ())
    return before != after and any(prediction.strip().casefold() == value.casefold() for value in readings)


def run_desktop_step(
    task: str,
    observe: Callable[[], Observation],
    plan: Callable[[str], dict[str, Any]],
    *,
    dispatch: Callable[[str], bool] | None = None,
    wait: Callable[[], Observation] | None = None,
) -> dict[str, Any]:
    """Default to planning only. A live client supplies guarded dispatch and a fresh sensor read."""
    start = perf_counter()
    with recording("desktop", task=task) as trace:
        before = observe()
        trace["before"] = before
        if not observed_properties(before):
            row: dict[str, Any] = dict(task=task, before=before, status="unreadable")
        else:
            sent = perf_counter()
            trace["prompt"] = state_prompt(task, before)
            row = dict(plan(trace["prompt"]), task=task, before=before)
            row["plan_ms"] = round(1000 * (perf_counter() - sent), 1)
            trace["run"] = row
            row = execute_desktop_step(row, observe, dispatch, wait, start)
        trace["run"] = row
        return row


def execute_desktop_step(
    row: dict[str, Any],
    observe: Callable[[], Observation],
    dispatch: Callable[[str], bool] | None,
    wait: Callable[[], Observation] | None,
    start: float,
) -> dict[str, Any]:
    """Recheck the exact state the planner relied on before issuing any input."""
    task, before = row["task"], row["before"]
    try:
        answer = json.loads(row["answer"])
    except (json.JSONDecodeError, TypeError):
        answer = None
    if answer is None or not valid_state_plan(task, before, answer):
        return dict(row, status="deferred" if answer == [None, None] else "invalid")
    if dispatch is None or wait is None:
        return dict(row, status="dry-run")
    current = observe()
    if current != before:
        return dict(row, status="stale", current=current)
    execute = perf_counter()
    if not dispatch(answer[0]):
        return dict(row, status="refused")
    ack = perf_counter()
    after = wait()
    confirmed = state_confirmed(task, before, after, answer)
    end = perf_counter()
    return dict(
        row,
        status="observed",
        after=after,
        confirmed=confirmed,
        dispatch_ms=round(1000 * (ack - execute), 1),
        check_ms=round(1000 * (end - ack), 1),
        total_ms=round(1000 * (end - start), 1),
    )


def score_desktop_step(row: dict[str, Any], gold: list[str | None]) -> str:
    """Score the actual task outcome separately from the planner's reading."""
    action, target = gold
    if target is None:
        return "deferred" if row["status"] == "deferred" else "miss"
    if row["status"] != "observed" or row["before"] == row["after"]:
        return "miss"
    required = observed_properties(target)
    if row["after"] != target and (not required or not required.items() <= observed_properties(row["after"]).items()):
        return "miss"
    choice, prediction = json.loads(row["answer"])
    if choice != action:
        return "miss"
    if isinstance(prediction, dict):
        matched = state_confirmed(row["task"], row["before"], row["after"], [choice, prediction])
    else:
        matched = confirms_desktop_prediction(row["before"], row["after"], prediction)
    if matched:
        return "verified"
    return "outcome only"


if __name__ == "__main__":
    from tandem.eval.desktop import cases
    from tandem.eval.planner import DEEPSEEK, TERRA

    tasks = cases()
    rows = list(map(json.loads, (DATA / "desktop-live.jsonl").read_text().splitlines()))
    matched = set.intersection(
        *({r["task"] for r in rows if r["model"] == model and r["status"] == "observed"} for model in (DEEPSEEK, TERRA))
    )
    for model in (DEEPSEEK, TERRA):
        runs = [r for r in rows if r["model"] == model]
        if (
            len(runs) != len(tasks)
            or {r["task"] for r in runs} != tasks.keys()
            or any(r["effort"] != "low" for r in runs)
        ):
            raise ValueError(f"Expected exactly one low-effort run per task for {model}")
        print(model, "low")
        results = []
        for row in runs:
            result = score_desktop_step(row, tasks[row["task"]][1])
            results.append(result)
            if result in ("miss", "outcome only"):
                print(row["task"], result, row["answer"], row.get("after"))
        print(
            results.count("verified"),
            "verified,",
            results.count("outcome only"),
            "outcomes only,",
            results.count("deferred"),
            "correct deferrals",
        )
        completed = [r for r in runs if r["task"] in matched]
        print("Median timings on", len(matched), "shared actions")
        for key in ("plan_ms", "dispatch_ms", "check_ms", "total_ms"):
            print(key, round(median(r[key] for r in completed), 1))
