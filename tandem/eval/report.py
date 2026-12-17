"""Replay saved OpenRouter choices offline and measure incremental correct selections."""

import argparse
import json
import math
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from statistics import median
from typing import Any

from freefall.live.resolve import match_ax, words
from tandem.eval.cases import Case, load_cases
from tandem.eval.hosted import MODELS, PLANNER, Request, request_digest, selection_request


def baseline(case: Case) -> str | None:
    """Match known labels, including the row name when it is supplied."""

    def tokens(text: str) -> list[str]:
        return [word for word in words(text) if word not in {"the", "for", "a", "this"}]

    target = tokens(case.target)
    hits = [item for item in case.shortlist if tokens(item) == target]
    return hits[0] if len(hits) == 1 else None


def ambiguous_rows(case: Case) -> bool:
    """Defer when duplicate controls are visible and no unique row is named."""
    rows: dict[str, list[str]] = {}
    for title in case.shortlist:
        label, bracket, row = title.partition(" [")
        if bracket:
            rows.setdefault(label, []).append(row.removesuffix("]"))
    target = re.findall(r"\w+", case.target.lower())
    return any(len(names) > 1 and sum(name.lower() in target for name in names) != 1 for names in rows.values())


def upstream_match(case: Case) -> str | None:
    """Measure Freefall’s default word-overlap resolver as a separate reference."""
    role = "AXButton" if case.group == "control" else "AXMenuItem"
    match = match_ax(case.target, [{"title": item, "role": role} for item in case.shortlist])
    return match[0]["title"] if match else None


def read_log(path: Path, cases: list[Case], model: str) -> dict[str, dict[str, Any]]:
    return read_records(path, [c for c in cases if c.needs_call], model, selection_request)


def read_records(
    path: Path, requested: list[Case], model: str, build: Callable[[Case, str], Request]
) -> dict[str, dict[str, Any]]:
    """Refuse duplicate, incomplete or stale model outputs."""
    rows = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        if row["case"] in rows or row["model"] != model:
            raise ValueError(f"Duplicate case or wrong model in {path}")
        rows[row["case"]] = row
    if set(rows) != {c.key for c in requested}:
        raise ValueError(f"Incomplete or different case set in {path}")
    for c in requested:
        row = rows[c.key]
        _, body, options = build(c, model)
        if row["digest"] != request_digest(body) or row["pick"] not in [None, *options.values()]:
            raise ValueError(f"Stale or invalid result for {c.key}")
    return rows


def choose_threshold(examples: Iterable[tuple[Case, dict[str, Any]]]) -> float:
    """Maximize correct additions with at most 2% errors on accepted calibration calls."""
    picks = [(c.gold == row["pick"], row["score"]) for c, row in examples if row["pick"] is not None]
    best = (0, math.inf)
    for cutoff in [i / 100 for i in range(100)] + [0.995, 0.999, 1.0]:
        accepted = [hit for hit, score in picks if score >= cutoff]
        correct = sum(accepted)
        if correct >= 0.98 * len(accepted):
            best = max(best, (correct, cutoff))
    return best[1]


def counts(pairs: Iterable[tuple[Case, str | None]]) -> dict[str, Any]:
    """Count actions separately from deferrals and report Wilson error intervals."""
    correct = wrong = deferred = 0
    for case, pick in pairs:
        if pick is None:
            deferred += 1
        elif pick == case.gold:
            correct += 1
        else:
            wrong += 1
    accepted = correct + wrong
    stats: dict[str, Any] = dict(accepted=accepted, correct=correct, wrong=wrong, deferred=deferred)
    if accepted:
        p = wrong / accepted
        z = 1.96
        center = p + z * z / (2 * accepted)
        radius = z * math.sqrt((p * (1 - p) + z * z / (4 * accepted)) / accepted)
        stats["error_pct"] = round(100 * p, 2)
        stats["wilson95_pct"] = [
            round(100 * max(0, x) / (1 + z * z / accepted), 2) for x in (center - radius, center + radius)
        ]
    return stats


def score_model(
    held: list[Case], simple: dict[str, str | None], log: dict[str, dict[str, Any]], threshold: float | None
) -> dict[str, Any]:
    """Score the fixed policy, including deferrals and shortlist misses."""
    unresolved = [c for c in held if not simple[c.key]]
    picks = simple.copy()
    calls = []
    for case in unresolved:
        if not case.shortlist:
            continue
        row = log[case.key]
        calls.append(row)
        if row["pick"] is not None and (threshold is None or row["score"] >= threshold):
            picks[case.key] = row["pick"]

    warm = sorted(row["ms"] for row in calls if not row["cold"])
    extra = counts((c, picks[c.key]) for c in unresolved)
    cost = sum(row.get("cost", 0) for row in calls)
    wrong = [c for c in held if picks[c.key] and picks[c.key] != c.gold]
    return {
        "threshold": "off" if threshold == math.inf else threshold,
        "held": counts((c, picks[c.key]) for c in held),
        "extra": extra,
        "row_guard": counts((c, None if ambiguous_rows(c) else picks[c.key]) for c in held),
        "by_group": {
            g: counts((c, picks[c.key]) for c in held if c.group == g) for g in sorted({c.group for c in held})
        },
        "wrong": [c.key for c in wrong],
        "tasks_with_errors": len({c.task for c in wrong}),
        "calls": len(calls),
        "errors": sum("error" in row for row in log.values()),
        "cold_ms": next(row["ms"] for row in log.values() if row["cold"]),
        "median_ms": round(median(warm), 2),
        "p95_ms": warm[math.ceil(0.95 * len(warm)) - 1],
        "under_300_pct": round(100 * sum(t < 300 for t in warm) / len(warm), 1),
        "cost": cost,
        "per_extra_correct": cost / extra["correct"] if extra["correct"] else None,
        "experiment_cost": sum(row.get("cost", 0) for row in log.values()),
        "versions": sorted({row["version"] for row in log.values() if "version" in row}),
        "providers": sorted({row["provider"] for row in log.values() if row.get("provider")}),
    }


def evaluate(directory: Path, validation: bool = False) -> dict[str, Any]:
    """Always tune on the original calibration tasks, even for the fresh control set."""
    initial = load_cases()
    calibration = [c for c in initial if c.calibration and c.shortlist and not baseline(c)]
    cases = load_cases(validation=True) if validation else initial
    held = [c for c in cases if not c.calibration]
    simple = {c.key: baseline(c) for c in held}
    available = [c for c in held if c.gold]
    result = {
        "held": len(held),
        "available": len(available),
        "shortlisted": sum(c.gold in c.shortlist for c in available),
        "stock": counts((c, upstream_match(c)) for c in held),
        "baseline": counts((c, simple[c.key]) for c in held),
    }
    for model in MODELS:
        filename = model.split("/")[1] + ".jsonl"
        log = read_log(directory / filename, initial, model)
        cutoff = None if model == PLANNER else choose_threshold((c, log[c.key]) for c in calibration)
        if validation:
            log = read_log(directory / "validation" / filename, cases, model)
        result[model] = score_model(held, simple, log, cutoff)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--validation", action="store_true")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.directory, args.validation), indent=2))
