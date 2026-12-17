"""Check planner predictions against fresh Freefall and Cua observations."""

import json
import re
from typing import Any

from tandem.eval.checkpoint import confirmed

Labels = list[tuple[str, str]]


def expectation(app: str, prediction: str, before: Labels) -> tuple[str, str]:
    """Translate the planner's compact result into a role and a label or zoom direction."""
    if app == "xournal":
        if prediction in ("+", "-") or prediction.endswith("%"):
            return "slider", prediction
        pages = [v for role, v in before if role == "text" and re.fullmatch(r"of \d+, PDF Page \d+", v)]
        if prediction.isdecimal() and len(pages) == 1:
            return "text", pages[0].rsplit(" ", 1)[0] + " " + prediction
        raise ValueError(f"No page or zoom expectation for {prediction!r}")
    if app == "papers" and (prediction.isdecimal() or prediction == "Perform a Search"):
        return "text", prediction
    return "button", prediction


def zoom_percent(labels: Labels) -> int | None:
    """Read a unique zoom slider. A toolbar button can also contain a percentage."""
    values = [int(v[:-1]) for r, v in labels if r == "slider" and re.fullmatch(r"[0-9]+%", v)]
    return values[0] if len(values) == 1 else None


def verified_step(
    expected: tuple[str, str],
    before: Labels,
    after: Labels,
    check: dict[str, Any],
    *,
    acknowledged: bool,
    fresh: bool,
) -> bool:
    """Advance only after a successful press with matching post-action evidence."""
    if not acknowledged or not fresh:
        return False
    role, label = expected
    if role == "slider" and label in ("+", "-"):
        start, end = zoom_percent(before), zoom_percent(after)
        if start is None or end is None or (end <= start if label == "+" else end >= start):
            return False
        label = f"{end}%"
    return confirmed(label, [v for _, v in before], [v for r, v in after if r == role], check)


def plan_prompt(app: str, task: str, labels: Labels) -> str:
    """Describe the small set of supported document controls without sending a screenshot."""
    buttons = {"Next", "Go to last page", "Go to first page", "Zoom in", "Zoom out", "Zoom to 100%"}
    if app == "xournal":
        state = "; ".join(v for r, v in labels if r in ("text", "slider") and v)
        rule = (
            'For the expected result use just the desired page number (e.g. 3), "+" if zoom must increase, '
            '"-" if zoom must decrease, "100%" to restore actual size. Never guess the zoom increment.'
        )
    elif app == "papers":
        buttons = {"Search", "Edit Document", "Close Menu"}
        state = "; ".join(v for _, v in labels if v in buttons or v in ("1", "Perform a Search"))
        rule = (
            "Search toggles the search panel. Close Menu hides the editing toolbar. Never close the app. "
            "Return only the exact newly visible label as the result, with no explanation. "
            "Known labels include 1 (page list), Perform a Search (search view), "
            "Close Menu (editing toolbar), Edit Document (regular document)."
        )
    else:
        raise ValueError(f"Unsupported app: {app}")
    available = [v for role, v in labels if role == "button" and v in buttons]
    return (
        "Plan the complete job as a JSON array of pairs [exact button name, expected result as a string], "
        "one pair for each press. No markdown.\n"
        f"{rule}\nCurrent buttons (some may initially be disabled): {available}\nCurrent state: {state}\nUser request: {task}"
    )


def recovery_prompt(task: str, unavailable: str, expected: str, labels: Labels) -> str:
    """Keep the planned outcome fixed when a predicted button is missing."""
    current = [v for r, v in labels if r == "button"]
    return (
        "Choose one currently visible button to achieve the remaining result. "
        "A toggle can undo its own action. Return only the exact button name, or NONE if unsure.\n"
        f"Original task: {task}\nUnavailable button: {unavailable}\n"
        f"Required new label: {expected}\nCurrent buttons: {current}\n"
        f"Current text: {[v for r, v in labels if r == 'text']}"
    )


def replay_session(row: dict[str, Any]) -> list[float]:
    """Return timings for verified steps. Reject evidence of any press after a stop."""

    times = []
    observations = row["observations"]
    app = row["name"].split("-")[0]
    for index, sample in enumerate(observations):
        action, prediction = row["plan"][index]
        if "blocked" in sample:
            if sample["blocked"] != action or index != len(observations) - 1:
                raise ValueError("Invalid blocked step")
            break
        before = sample["before"]
        check = {
            "status": sample["status"],
            "stable": sample["stable"],
            "predicates": [{"observed_json": json.dumps({"label": sample["observed"]})}],
        }
        passed = verified_step(
            expectation(app, prediction, before),
            before,
            sample["after"],
            check,
            acknowledged=sample["ack"],
            fresh=sample["fresh"],
        )
        if passed != sample["passed"] or (not passed and index != len(observations) - 1):
            raise ValueError(f"Invalid continuation at {row['name']} step {index + 1}")
        if passed:
            times.append(sample["ms"])
    if len(times) == len(observations) < len(row["plan"]):
        raise ValueError("Incomplete session")
    return times


if __name__ == "__main__":
    from pathlib import Path
    from statistics import median

    path = Path(__file__).with_name("replays") / "sessions.jsonl"
    sessions = list(map(json.loads, path.read_text().splitlines()))
    matched = {row["name"] for row in sessions if row["run"] == "control"}
    for run in ("control", "measured", "recovery", "repeat"):
        durations = []
        comparable = []
        for row in sessions:
            if row["run"] == run:
                times = replay_session(row)
                print(run, row["name"], len(times), "verified of", len(row["plan"]))
                durations.extend(times)
                if run in ("control", "measured") and row["name"] in matched:
                    comparable.extend(times)
        print(f"Median of {len(durations)} verified steps {median(durations):.1f} ms")
        if comparable:
            print(f"Same {len(comparable)} steps {median(comparable):.1f} ms")
