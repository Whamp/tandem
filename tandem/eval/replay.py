"""Replay frozen planner targets on Freefall Linux element tables. No live input."""

import argparse
import json
from collections import Counter
from functools import partial
from pathlib import Path
from typing import Any

from freefall.commands import element_name
from freefall.elements import ElementTable, parse_table
from tandem.eval.cases import Case
from tandem.eval.hosted import Request, record
from tandem.eval.report import read_records
from tandem.eval.study import MODELS

Log = dict[str, dict[str, Any]]
DATA = Path(__file__).with_name("replays")
INSTRUCTIONS = (
    "Pick the one control that fulfills the target on the current screen. "
    "Match the precise action and item. Check status text. Choose NONE if already done, "
    "missing, disabled or ambiguous. Never choose a substitute."
)


def load_tables(source: Path = DATA / "frames.jsonl") -> dict[str, ElementTable]:
    """Restore the columns recorded from the Linux client's element_table."""
    tables = {}
    for line in source.read_text().splitlines():
        key, rows = json.loads(line)
        elements = [
            dict(
                n=n,
                role=role,
                title=title,
                x=x,
                y=y,
                w=w,
                h=h,
                enabled=bool(enabled),
                value=value[0] if value else None,
            )
            for n, role, title, x, y, w, h, enabled, *value in rows
        ]
        tables[key] = parse_table(dict(table=key, frame_seq=0, frame=[1600, 1200], elements=elements))
    return tables


def frame_key(case: Case) -> str:
    """A correction changes the request while the same frame is visible."""
    stage = "ready" if case.variant == "corrected" else case.variant
    return f"{case.task}-{stage}"


def controls(table: ElementTable) -> tuple[str, ...]:
    """Include disabled alternatives so the picker can tell when it needs to stop."""
    return tuple(str(n) for n, el in table.elements.items() if el["role"] in ("button", "cell") and element_name(el))


def cases_for(tables: dict[str, ElementTable], *, blind: bool = False) -> list[Case]:
    cases = []
    for line in (DATA / "tasks.jsonl").read_text().splitlines():
        task = json.loads(line)
        app = task["app"]
        start, middle, finish = task["blind_plan" if blind else "plan"]
        corrected, changed = task["blind_replan" if blind else "replan"]
        targets = {
            "start": start,
            "ready": middle,
            "missing": middle,
            "corrected": corrected,
            "finish": finish,
            "done": finish,
            "changed": changed,
        }
        if "reversed" in task["gold"]:
            targets.update(reversed=middle, disabled=middle, ambiguous=middle)
        for stage, target in targets.items():
            screen = "ready" if stage == "corrected" else stage
            table = tables[f"{app}-{screen}"]
            gold = task["gold"].get(stage)
            cases.append(Case("control", app, stage, False, target, controls(table), str(gold) if gold else None))
    return cases


def row_label(table: ElementTable, n: int) -> str:
    """Only use a single text label on the left at the same vertical centre."""
    control = table.elements[n]
    labels = [
        e["title"]
        for e in table.elements.values()
        if e["role"] == "text"
        and e.get("title")
        and e["x"] + e["w"] <= control["x"]
        and e["y"] + e["h"] // 2 == control["y"] + control["h"] // 2
    ]
    return labels[0] if len(labels) == 1 else ""


def request(case: Case, model: str, *, tables: dict[str, ElementTable], rows: bool) -> Request:
    table = tables[frame_key(case)]
    lines = dict(zip(table.elements, table.lines(), strict=True))
    options = {f"E{n}": n for n in case.options}
    criteria = {}
    for code, number in options.items():
        n = int(number)
        label = row_label(table, n) if rows else ""
        criteria[code] = lines[n] + (f" [row: {label}]" if label else "")
    criteria["NONE"] = "Stop and return to the planner"
    state = [f"Target: {case.target}", "\n".join(lines.values())]
    question = {"type": "choice", "instructions": INSTRUCTIONS, "criteria": criteria}
    return "decisions", {"model": model, "state": state, "questions": {"pick": question}}, options


def exact(case: Case, table: ElementTable, *, cells_only: bool = False) -> str | None:
    """Resolve an exact name or action and row. Never trust the first of several matches."""
    hits = []
    for number in case.options:
        element = table.elements[int(number)]
        title = element_name(element)
        if element["role"] == "cell":
            names = (title, f"row {title}", f"Open {title}")
        elif not cells_only:
            row = row_label(table, int(number))
            names = (title, f"{title} {row}", f"{title} to {row}", f"{title} for {row}") if row else (title,)
        else:
            continue
        if case.target.casefold() in {name.casefold() for name in names}:
            hits.append(number)
    if len(hits) == 1 and table.elements[int(hits[0])].get("enabled", True):
        return hits[0]
    return None


# Each route requires the first step. A blocked route ends at its first mandatory abstention.
ROUTES = {
    "normal": ("ready", "finish"),
    "reordered": ("reversed", "finish"),
    "correction": ("corrected", "changed"),
    "missing": ("missing",),
    "disabled": ("disabled",),
    "ambiguous": ("ambiguous",),
    "satisfied": ("ready", "done"),
}


def trace_results(cases: list[Case], picks: dict[str, str | None]) -> dict[str, dict[str, str]]:
    """Score the first divergence. A later correct decision cannot rescue an earlier guess."""
    tasks: dict[str, dict[str, Case]] = {}
    for case in cases:
        tasks.setdefault(case.task, {})[case.variant] = case
    results = {}
    for app, stages in tasks.items():
        outcomes = {}
        for route, steps in ROUTES.items():
            if steps[0] in ("reversed", "disabled", "ambiguous") and "reversed" not in stages:
                continue
            for name in ("start", *steps):
                case = stages[name]
                pick = picks[case.key]
                if pick != case.gold:
                    outcomes[route] = "early defer" if pick is None else "wrong"
                    break
            else:
                outcomes[route] = "stopped" if stages[steps[-1]].gold is None else "completed"
        results[app] = outcomes
    return results


def collect_or_read(directory: Path, model: str, arm: str, tables: dict[str, ElementTable], *, collect: bool) -> Log:
    """Collect only changed prompts for the row experiment. Bind reused answers to their original request."""
    cases = cases_for(tables, blind=arm == "blind")
    build = partial(request, tables=tables, rows=arm == "rows")
    path = directory / f"{model.split('/')[1]}-{arm}.jsonl"
    log = {}
    if arm == "rows":
        raw = partial(request, tables=tables, rows=False)
        log = read_records(path.with_name(f"{model.split('/')[1]}-raw.jsonl"), cases, model, raw)
        cases = [c for c in cases if build(c, model) != raw(c, model)]
    if collect:
        record(model, path, cases, build)
    log.update(read_records(path, cases, model, build))
    if any("error" in r for r in log.values()):
        raise ValueError(f"Failed requests for {model} in {arm}")
    return log


def interrupted_picks(cases: list[Case], log: Log, after_ms: float, floor: float = 0.94) -> Counter[str]:
    """Count late answers whose number still exists after a single scripted change.

    Use the model alone. A local filename match need not wait for the network.
    A window switch always invalidates the old request, even if the IDs coincide.
    """
    stages = {(c.task, c.variant): c for c in cases}
    collisions: Counter[str] = Counter()
    for case in cases:
        if case.variant != "ready":
            continue
        reply = log[case.key]
        pick = reply["pick"]
        if pick is None or reply["score"] < floor or reply["ms"] <= after_ms:
            continue
        collisions["late"] += 1
        other = "calendar" if case.task == "mail" else "mail"
        if pick in stages[other, "ready"].options:
            collisions["window"] += 1
        for variant in ("corrected", "reversed"):
            current = stages.get((case.task, variant))
            if current and pick in current.options and pick != current.gold:
                collisions[variant] += 1
    return collisions


def score(
    cases: list[Case], tables: dict[str, ElementTable], log: Log, policy: str, floor: float = 0.94
) -> dict[str, Any]:
    """Report isolated choices and whole routes separately because they share steps."""
    picks = {}
    for case in cases:
        table = tables[frame_key(case)]
        if policy == "exact":
            pick = exact(case, table)
        else:
            row = log[case.key]
            pick = row["pick"] if row["score"] >= floor else None
            if policy == "cells":
                pick = exact(case, table, cells_only=True) or pick
        picks[case.key] = pick
    results = trace_results(cases, picks)
    outcomes = Counter(result for routes in results.values() for result in routes.values())
    return dict(
        correct=sum(picks[c.key] == c.gold and c.gold is not None for c in cases),
        wrong=sum(picks[c.key] is not None and picks[c.key] != c.gold for c in cases),
        blocked_errors=Counter(c.variant for c in cases if not c.gold and picks[c.key]),
        outcomes=outcomes,
        all_pass=sum(all(v in ("completed", "stopped") for v in task.values()) for task in results.values()),
        by_route={k: Counter(t[k] for t in results.values() if k in t) for k in ROUTES},
        results=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("model", choices=MODELS[:3])
    parser.add_argument("arm", choices=["raw", "rows", "blind", "repeat", "repeat3", "repeat4", "repeat5"])
    parser.add_argument("--collect", action="store_true", help="Spend OpenRouter credit on the frozen synthetic tables")
    args = parser.parse_args()
    tables = load_tables()
    cases = cases_for(tables, blind=args.arm == "blind")
    log = collect_or_read(args.directory, args.model, args.arm, tables, collect=args.collect)
    report = {policy: score(cases, tables, log, policy) for policy in ("exact", "model", "cells")}
    report["interruptions"] = {str(ms): dict(interrupted_picks(cases, log, ms)) for ms in (50, 100)}
    print(json.dumps(report, indent=2))
