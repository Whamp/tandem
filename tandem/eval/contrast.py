"""Matched available and unavailable requests with constant list size and reversed order."""

from dataclasses import replace
from pathlib import Path
from random import Random

from tandem.eval.cases import Case, load_cases


def contrast_cases() -> list[Case]:
    """Reverse only the options. No reranking or change in the set of candidates."""
    cases = []
    group = ""
    parentheses = True
    for line in Path(__file__).with_name("contrast.txt").read_text().splitlines():
        if line.startswith("["):
            group = line.strip("[]")
        elif line and not line.startswith("#"):
            *fields, nearby = line.split("|")
            items = nearby.split(",")
            if group == "rows":
                label, verb, left, right, missing = fields
                pair = [f"{label} [{left}]", f"{label} [{right}]"]
                positive = f"{verb} ({left})" if parentheses else f"{verb} for {left}"
                parentheses = not parentheses
                variants = [
                    ("named", positive, pair + items, pair[0]),
                    ("ambiguous", verb, pair + items, None),
                    ("other", f"{verb} in {right}", pair + items, pair[1]),
                    ("absent", f"{verb} for {missing}", pair + items, None),
                ]
            else:
                label, second, first_request, second_request = fields
                both = [label, second, *items[:-1]]
                variants = [
                    ("first", first_request, both, label),
                    ("second", second_request, both, second),
                    ("missing1", first_request, [items[-1], second, *items[:-1]], None),
                    ("missing2", second_request, [label, *items], None),
                ]
            for variant, target, pool, gold in variants:
                options = list(pool)
                Random(label).shuffle(options)
                for suffix, order in (("", options), ("-reverse", options[::-1])):
                    scope = "control" if group == "rows" else group
                    focus = "Chrome" if scope == "chrome" else None
                    cases.append(Case(scope, label, variant + suffix, False, target, tuple(order), gold, focus))
    return cases


def focus_cases() -> list[Case]:
    """A planner names a different event while the old calendar selection persists."""
    events = [
        ("Creative review", "Crit", "Crit prep"),
        ("Design sync", "Design handoff", "Design handoff prep"),
        ("Team lunch", "Team retro", "Team retro notes"),
        ("Budget Q1", "Budget Q2", "Budget Q3"),
        ("Planning", "Planning follow-up", "Planning follow-up draft"),
        ("1:1 with Sam", "1:1 with Samira", "1:1 with Sami"),
        ("Lab tour", "Lab meeting", "Lab meeting prep"),
        ("Check-in", "Client check-in", "Client sign-off"),
        ("Release review", "Release", "Pre-release"),
        ("Office hours", "Office move", "Office move planning"),
        ("Standup", "Standup West", "Standup East"),
        ("Readout", "Readout 2", "Readout 3"),
    ]
    cases = []
    for selected, target, nearby in events:
        for present in (True, False):
            labels = [selected, target if present else "Lunch break", nearby, "Open hours"]
            Random(selected).shuffle(labels)
            options = tuple(f"Reschedule [{title}]" for title in labels)
            gold = f"Reschedule [{target}]" if present else None
            for variant, focus in (("neutral", None), ("selected", selected)):
                name = variant + ("-available" if present else "-missing")
                cases.append(
                    Case("control", target, name, False, f"Move the event named {target}", options, gold, focus)
                )
    return cases


def large_cases() -> list[Case]:
    """Stress retrieval with 90 labels, replacing the target in the same slot for missing cases."""
    tasks = [
        c for c in load_cases() + load_cases(validation=True) if c.group == "control" and c.variant == "paraphrase"
    ]
    pool = sorted(c.task for c in tasks)
    cases = []
    for case in tasks:
        options = pool.copy()
        Random(case.task).shuffle(options)
        cases.append(replace(case, options=tuple(options)))
        options[options.index(case.task)] = "Preferences"
        cases.append(replace(case, options=tuple(options), variant="absent", gold=None))
    return cases
