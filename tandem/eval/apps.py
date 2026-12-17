"""Compare proposed picks with observed results from scripted Freefall sessions on Omarchy."""

import argparse
import json
from collections import Counter
from functools import partial
from pathlib import Path
from typing import Any

from freefall.elements import ElementTable
from tandem.eval.cases import Case
from tandem.eval.hosted import record
from tandem.eval.replay import DATA, MODELS, Log, controls, exact, frame_key, load_tables, request
from tandem.eval.report import read_records


def load_workflows(plan: str) -> tuple[list[Case], dict[str, ElementTable], dict[str, str]]:
    """Stop each trace at its first denied, ineffective or unverified action."""
    frames = load_tables(DATA / "app_frames.jsonl")
    cases = []
    tables = {}
    outcomes = {}
    for line in (DATA / "apps.jsonl").read_text().splitlines():
        task = json.loads(line)
        name = task["name"]
        outcomes[name] = task["outcome"]
        steps = zip(task["frames"][:-1], task[plan], task["expected"], strict=True)
        for index, (key, target, expected) in enumerate(steps, 1):
            table = frames[key]
            gold = str(expected) if expected is not None else None
            case = Case("control", name, str(index), False, target, controls(table), gold)
            tables[frame_key(case)] = table
            cases.append(case)
    return cases, tables, outcomes


def score_workflows(
    cases: list[Case], tables: dict[str, ElementTable], outcomes: dict[str, str], log: Log, policy: str
) -> dict[str, Any]:
    """Credit an outcome only when the entire proposed sequence matches the recorded path."""
    results = {}
    inferred = 0
    for case in cases:
        if case.task in results:
            continue
        pick = None
        if case.target != "NONE":
            if policy != "model":
                pick = exact(case, tables[frame_key(case)])
            if pick is None and policy != "exact":
                inferred += 1
                row = log[case.key]
                if row["score"] >= 0.94:
                    pick = row["pick"]
        if pick != case.gold:
            results[case.task] = "early stop" if pick is None else "wrong pick"
    for name, outcome in outcomes.items():
        results.setdefault(name, outcome)
    return {"outcomes": Counter(results.values()), "model_calls": inferred, "paths": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("model", choices=("exact", *MODELS[:3]))
    parser.add_argument("plan", choices=["plans", "revised", "intent", "next"])
    parser.add_argument(
        "--collect", action="store_true", help="Spend OpenRouter credit on saved app tables and targets"
    )
    args = parser.parse_args()
    cases, tables, outcomes = load_workflows(args.plan)
    if args.model == "exact":
        print(json.dumps(score_workflows(cases, tables, outcomes, {}, "exact"), indent=2))
        raise SystemExit
    requested = [c for c in cases if c.target != "NONE"]
    build = partial(request, tables=tables, rows=False)
    path = args.directory / f"{args.model.split('/')[1]}-{args.plan}.jsonl"
    if args.collect:
        record(args.model, path, requested, build)
    log = read_records(path, requested, args.model, build)
    if any("error" in row for row in log.values()):
        raise ValueError(f"Failed requests in {path}")
    print(
        json.dumps(
            {p: score_workflows(cases, tables, outcomes, log, p) for p in ("exact", "model", "fallback")}, indent=2
        )
    )
