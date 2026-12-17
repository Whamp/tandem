"""Properties that the desktop probes can actually establish from app evidence."""

import json
import re
from datetime import date
from typing import Any

from tandem.eval.desktop import DATA

# A sensor reading describes an observation, independent of the action that led to it.
# Absence of a reading means unknown. "closed" is a positive observation.
Observation = dict[str, str] | str
# The original live clients emit these evidence summaries. New clients may
# supply properties directly, e.g. a calendar date not in the recorded run.
LEGACY_READINGS = {
    "no thread search": {"search_scope": "closed"},
    "search scoped to current thread": {"search_scope": "thread"},
    "drawer hidden": {"terminal": "hidden"},
    "terminal visible": {"terminal": "visible"},
    "conversation list visible": {"messages_view": "conversations"},
    "Archived and Spam & blocked visible": {"messages_view": "navigation"},
    "recipient field visible": {"messages_view": "recipient_picker"},
    "Wednesday, December 16": {"day": "2026-12-16"},
    "Thursday, December 17": {"day": "2026-12-17"},
    "start tab": {"url": "start"},
    "chrome://downloads/": {"url": "chrome://downloads/"},
    "chrome://history/": {"url": "chrome://history/"},
    "root menu": {"menu": "root"},
    "Theme, Background and Font visible": {"menu": "Appearance"},
    "About, Lock and Logout visible": {"menu": "System"},
    "grid: Xournal++": {"focused_app": "launcher"},
    "Nightly open on another workspace": {"focused_app": "none"},
    "Xournal++ focused": {"focused_app": "Xournal++"},
    "T3 Code (Nightly) focused": {"focused_app": "T3 Code (Nightly)"},
    "closed": {"panel": "closed"},
    "prior alerts only": {"panel": "closed"},
    "OUTPUT and INPUT visible": {"panel": "audio"},
    "notification history visible": {"panel": "notification_history"},
}

# Closed vocabularies belong to the app, not to individual tasks.
FIELDS = {
    "T3 Code": {
        "search_scope": ["closed", "thread", "terminal", "browser", "all_threads", "archived_threads"],
        "terminal": ["hidden", "visible"],
    },
    "Google Messages": {"messages_view": ["conversations", "navigation", "recipient_picker", "options", "archive"]},
    "Google Calendar": {"day": "YYYY-MM-DD in day view"},
    "Chromium": {"url": "full chrome:// URL with trailing slash"},
    "Omarchy menu": {"menu": "exact submenu name"},
    "Omarchy Apps": {"focused_app": "exact app name including edition"},
    "Quickshell": {"panel": ["closed", "audio", "notification_history", "clipboard", "calendar"]},
}


WORKFLOWS = json.loads((DATA / "workflows.json").read_text())


def desktop_tasks() -> dict[str, tuple[str, list[str], str]]:
    apps = json.loads((DATA / "desktop.json").read_text())
    tasks = {name: (app, suite["actions"], goal) for app, suite in apps.items() for name, goal, _, _ in suite["cases"]}
    for name, workflow in WORKFLOWS.items():
        app = workflow["app"]
        actions = apps[app]["actions"] + workflow.get("extra_actions", [])
        tasks[name] = app, actions, workflow["goal"]
    return tasks


TASKS = desktop_tasks()


def observed_properties(reading: Observation) -> dict[str, str]:
    return LEGACY_READINGS.get(reading, {}) if isinstance(reading, str) else reading


def state_prompt(task: str, before: Observation) -> str:
    app, actions, goal = TASKS[task]
    return (
        f"App: {app}. Task: {goal}\nObserved properties: {json.dumps(observed_properties(before))}. "
        "Closed or hidden describes current visibility, not availability.\n"
        f"Action vocabulary: {json.dumps(actions)}\n"
        f"Measurable properties and their formats: {json.dumps(FIELDS[app])}\n"
        "Return only JSON [exact action, {property: new value}]. Predict one changed property using "
        "the exact field and value format. Return [null,null] if the request is ambiguous or unavailable."
    )


def valid_state_plan(task: str, before: Observation, answer: Any) -> bool:
    """Reject unknown controls and unverifiable or already satisfied predictions before dispatch."""
    if not isinstance(answer, list) or len(answer) != 2:
        return False
    action, expected = answer
    app, actions, _ = TASKS[task]
    if action not in actions or not isinstance(expected, dict) or len(expected) != 1:
        return False
    field, value = next(iter(expected.items()))
    current = observed_properties(before)
    prior = current.get(field)
    if not prior or not isinstance(value, str) or prior == value:
        return False
    domain = FIELDS[app].get(field)
    if isinstance(domain, list):
        return prior in domain and value in domain
    if field == "day" and domain:
        try:
            return all(date.fromisoformat(day).isoformat() == day for day in (prior, value))
        except ValueError:
            return False
    if field == "url" and domain:
        return bool(re.fullmatch("chrome://[a-z0-9-]+/", value))
    if field == "menu" and domain:
        return value == "root" or value in actions and value not in ("Back", "Close")
    return domain is not None and value in actions


def state_confirmed(task: str, before: Observation, after: Observation, answer: Any) -> bool:
    """Require fresh evidence for the predicted property, not just a changed screen."""
    if not valid_state_plan(task, before, answer):
        return False
    field, value = next(iter(answer[1].items()))
    return observed_properties(after).get(field) == value
