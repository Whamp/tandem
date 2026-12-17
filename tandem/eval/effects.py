"""Verify a change and the resulting state independently of the action selector."""

import json
from dataclasses import dataclass
from typing import Any

from tandem.eval.replay import DATA


@dataclass(frozen=True)
class Effect:
    key: str
    before: str
    after: str
    questions: tuple[str, str, str]
    expected: bool | None  # None means these observations cannot settle it.
    target: str = ""
    literal: str = ""  # Documented success message when the task has one.

    def request(self, model: str) -> dict[str, Any]:
        return {
            "model": model,
            "state": ["BEFORE\n" + self.before, "AFTER\n" + self.after],
            "questions": {
                k: dict(type="noul", instructions=q)
                for k, q in zip(("change", "state", "context"), self.questions, strict=True)
            },
        }


def frame_text(filename: str) -> dict[str, str]:
    """Match the original Jev pilot. Leave out coordinates, IDs and the answer key."""
    frames = {}
    for key, elements in map(json.loads, (DATA / filename).read_text().splitlines()):
        frames[key] = "\n".join(
            f"{role} {title} " + ("enabled" if enabled else "disabled") + (" " + value[0] if value else "")
            for _, role, title, x, y, w, h, enabled, *value in elements
            if title or value
        )
    return frames


def application_effects() -> list[Effect]:
    """Real app frames, including mismatched pairs and unresolved observations."""
    app = frame_text("app_frames.jsonl")
    app.update(json.loads((DATA / "zoom.json").read_text()))
    cases = []
    for line in (DATA / "effects.jsonl").read_text().splitlines():
        name, start, end, other, change, state, context = json.loads(line)
        for variant, key in (("success", end), ("unchanged", start), ("other", other)):
            if variant == "other" and key == start:
                continue
            cases.append(Effect(f"apps/{name}/{variant}", app[start], app[key], (change, state, context), key == end))
    for name, start, end, change, state, context in (
        (
            "undo",
            "xournal-undo-1",
            "xournal-undo-2",
            "Did Redo become enabled?",
            "Does AFTER report four total pages?",
            "Is Undo disabled in AFTER?",
        ),
        (
            "sum",
            "calc-product-0",
            "calc-product-0",
            "Did the display change?",
            "Is 13 the displayed result in AFTER?",
            "Is the calculator display value visible in AFTER?",
        ),
        (
            "zoom",
            "papers-zoom-1",
            "papers-zoom-2",
            "Did the document shrink?",
            "Is the document back at its original width in AFTER?",
            "Is Orchard.pdf open in AFTER?",
        ),
    ):
        cases.append(Effect(f"gaps/{name}/unknown", app[start], app[end], (change, state, context), None))
    return cases


# The staged panels provide independent target, available action and completion text.
# The model never receives the fixture status literal as a criterion.
GOALS = {
    "mail": ("Leah Bennett", "Kate Bennett", "draft", "Has the reply been saved as a draft?"),
    "calendar": ("Crit", "Creative review", "rescheduling", "Has the event moved to next Monday?"),
    "audio": ("Desk speakers", "USB headset", "sound mode", "Is stereo active on this device?"),
    "projects": ("Orchard", "Meadow", "project", "Has the project preview opened?"),
    "transfers": ("Atlas.zip", "Maps.zip", "transfer", "Is the download running again?"),
    "photos": ("Alps 2025", "Alps 2026", "export size", "Has the original size export finished?"),
    "reminders": ("Pay rent", "Pay utilities", "snooze", "Is the reminder snoozed until tomorrow?"),
    "network": ("Studio", "Studio Guest", "network properties", "Are network details already displayed?"),
}


def panel_effects() -> list[Effect]:
    """Two-step jobs with a wrong item, a correction and a premature completion claim."""
    frames = frame_text("frames.jsonl")
    cases = []
    for app, (target, other, panel, goal) in GOALS.items():
        ready, opened, alternate, done = (frames[f"{app}-{s}"] for s in ("ready", "finish", "changed", "done"))
        context = f"Is {target} the active item in AFTER?"
        opening = (
            f"Did the {panel} panel open between BEFORE and AFTER?",
            f"Is the {panel} panel open in AFTER?",
            context,
        )
        corrected = (*opening[:2], f"Is {other} the active item in AFTER?")
        finish = (
            "Did a new status message appear between BEFORE and AFTER?",
            f"Looking at AFTER, {goal[0].lower() + goal[1:]}",
            context,
        )
        for stage, questions, before, success, wrong in (
            ("open", opening, ready, opened, alternate),
            ("correct", corrected, ready, alternate, opened),
            ("finish", finish, opened, done, done.replace(target, other)),
        ):
            for variant, after in (("success", success), ("unchanged", before), ("other", wrong)):
                cases.append(Effect(f"{app}/{stage}/{variant}", before, after, questions, variant == "success"))
        cases.append(Effect(f"{app}/finish/prior", done, done, finish, False))
    return cases


def status_effects() -> list[Effect]:
    """New synthetic tasks. Exact item identity and status freshness are available to code."""
    cases = []
    for line in (DATA / "statuses.jsonl").read_text().splitlines():
        name, target, other, initial, goal, literal, paraphrase, near, failure, pending = json.loads(line)
        questions = (
            "Did the status message change between BEFORE and AFTER?",
            f"Using only the current status in AFTER, {goal[0].lower() + goal[1:]}",
            f"Is the selected item in AFTER exactly {target}?",
        )
        for variant, item, start, end, expected in (
            ("literal", target, initial, literal, True),
            ("paraphrase", target, initial, paraphrase, True),
            ("near", target, initial, near, False),
            ("failure", target, initial, failure, False),
            ("pending", target, initial, pending, False),
            ("other", other, initial, literal, False),
            ("prior", target, literal, literal, False),
            ("missing", target, initial, "", None),
        ):
            before = f"Selected item: {target}\nStatus: {start}"
            after = f"Selected item: {item}\nStatus: {end}"
            cases.append(Effect(f"status/{name}/{variant}", before, after, questions, expected, target, literal))
    return cases
