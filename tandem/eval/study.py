"""Replay a selection experiment offline. Only --collect sends synthetic inputs to OpenRouter."""

import argparse
import json
import math
from collections.abc import Callable
from functools import partial
from pathlib import Path
from statistics import median
from typing import Any

from tandem.eval.cases import Case, load_cases
from tandem.eval.contrast import contrast_cases, focus_cases, large_cases
from tandem.eval.filtering import filtered
from tandem.eval.hosted import Request, choice_request, record, selection_request
from tandem.eval.report import baseline, read_log, read_records
from tandem.eval.screens import screen_request, screens

MODELS = ("baseten/elephant-1", "typesafe/jev-1.16", "liquid/d1.3", "baseten/bison-1")


def large_request(case: Case, model: str, *, full: bool) -> Request:
    """Use the same ID format and question for both list sizes."""
    pool = case.options if full else case.shortlist
    return choice_request(case, model, {f"B{i}": label for i, label in enumerate(pool)})


def focus_request(case: Case, model: str) -> Request:
    path, body, options = selection_request(case, model)
    if case.focus:
        body["state"].insert(0, f"Calendar. Previously inspected and still selected: {case.focus}.")
    return path, body, options


def strict_request(case: Case, model: str, *, build: Callable[[Case, str], Request]) -> Request:
    """Test a more specific description of NONE without hiding competing controls."""
    path, body, options = build(case, model)
    question = body["questions"]["pick"]
    question["instructions"] = (
        "Match the entire requested effect of one action. Preserve object identity, scope, direction and side effects. "
        "A similar label is not enough. Brackets identify the row. Choose NONE if the exact operation is unavailable "
        "or ambiguous, even when there is a close alternative."
    )
    question["criteria"]["NONE"] = (
        "No unique match. The closest action would change the wrong thing, do too much, or leave part of the request unmet."
    )
    return path, body, options


STUDIES = {
    "contrast": (contrast_cases, selection_request),
    "focus": (focus_cases, focus_request),
    "short": (large_cases, partial(large_request, full=False)),
    "all": (large_cases, partial(large_request, full=True)),
    "labels": (screens, partial(screen_request, mode="labels")),
    "structured": (screens, partial(screen_request, mode="structured")),
    "image": (screens, partial(screen_request, mode="image")),
}


def summarize(cases: list[Case], log: dict[str, dict[str, Any]], cutoff: float, guard: bool) -> dict[str, Any]:
    """Separate wrong choices from false acceptance of impossible requests."""
    picks = {}
    for case in cases:
        row = log[case.key]
        if "error" in row:
            raise ValueError(f"Failed request for {case.key}")
        pick = row["pick"]
        if row["score"] < cutoff or (guard and pick not in filtered(case).options):
            pick = None
        picks[case.key] = pick
    available = [c for c in cases if c.gold is not None]
    missing = [c for c in cases if c.gold is None]
    warm = sorted(row["ms"] for row in log.values() if not row["cold"])
    pairs = [(key, key + "-reverse") for key in picks if key + "-reverse" in picks]
    return {
        "available": len(available),
        "correct": sum(picks[c.key] == c.gold for c in available),
        "wrong_target": sum(picks[c.key] not in (None, c.gold) for c in available),
        "unavailable": len(missing),
        "false_accept": sum(picks[c.key] is not None for c in missing),
        "deferred": sum(p is None for p in picks.values()),
        "flips": sum(picks[a] != picks[b] for a, b in pairs),
        "pairs": len(pairs),
        "median_ms": median(warm),
        "p95_ms": warm[math.ceil(len(warm) * 0.95) - 1],
        "cost": sum(r["cost"] for r in log.values()),
    }


def replay_filters(original: Path, study: Path) -> None:
    """Compare removing options before collection with vetoing a pick on the original list."""
    model = "baseten/elephant-1"
    for validation, name in ((False, "mixed"), (True, "controls")):
        cases = load_cases(validation=validation)
        path = original / ("validation" if validation else "") / "elephant-1.jsonl"
        log = read_log(path, cases, model)
        held = [c for c in cases if not c.calibration and c.shortlist and not baseline(c)]
        changed = []
        before = log.copy()
        for case in held:
            reduced = filtered(case)
            if not reduced.shortlist:
                before[case.key] = dict(log[case.key], pick=None)
            elif reduced.shortlist != case.shortlist:
                changed.append(reduced)
        before.update(read_records(study / f"{name}.jsonl", changed, model, selection_request))
        for cutoff in (0.82, 0.94):
            for mode, rows in (("original", log), ("before", before), ("after", log)):
                stats = summarize(held, rows, cutoff, mode == "after")
                print(name, cutoff, mode, stats["correct"], stats["wrong_target"], stats["false_accept"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=STUDIES)
    parser.add_argument("model", choices=MODELS)
    parser.add_argument("path", type=Path)
    parser.add_argument("--collect", action="store_true", help="Spend credit to create a new log")
    parser.add_argument("--strict", action="store_true", help="Use the alternative abstention prompt")
    args = parser.parse_args()
    fixtures, build = STUDIES[args.study]
    if args.strict:
        build = partial(strict_request, build=build)
    cases = fixtures()
    if args.collect:
        record(args.model, args.path, cases, build)
    log = read_records(args.path, cases, args.model, build)
    for cutoff in (0, 0.82, 0.94):
        for guard in (False, True) if args.study in ("contrast", "focus") else (False,):
            print(cutoff, guard, json.dumps(summarize(cases, log, cutoff, guard)))
