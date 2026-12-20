"""Provider-reported usage only. Cached input and reasoning are subsets."""

from collections.abc import Iterable
from typing import Any

from tandem.eval.vision_cost import estimate


TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens")


def token_counts(metrics) -> dict:
    return {key: getattr(metrics, key, None) for key in TOKEN_FIELDS}


def api_usage(raw: dict) -> dict:
    return {
        "input_tokens": raw.get("prompt_tokens", raw.get("input_tokens")),
        "output_tokens": raw.get("completion_tokens", raw.get("output_tokens")),
        "cached_tokens": (raw.get("prompt_tokens_details") or {}).get("cached_tokens"),
        "reasoning_tokens": (raw.get("completion_tokens_details") or {}).get("reasoning_tokens"),
    }


def totals(calls: Iterable[dict[str, Any]]) -> dict:
    rows = list(calls)
    result = {"calls": len(rows), "images": sum(row.get("images", 0) for row in rows)}
    missing = {}
    for key in TOKEN_FIELDS:
        known = [row[key] for row in rows if row.get(key) is not None]
        result[key] = sum(known)
        if len(known) < len(rows):
            missing[key] = len(rows) - len(known)
    return {**result, "missing": missing}


def task_usage(record: dict) -> dict:
    planner = record.get("ticks")
    if planner is None:
        planner = [event for event in record.get("events", []) if event.get("kind") == "turn_done"]
    decisions = record.get("decision_calls", [])
    planner = [*planner, *(t["compaction"] for t in planner if t.get("compaction"))]
    helpers = record.get("helpers", [])
    route = record.get("rate_route")
    costs = [estimate(route, c) for c in [*planner, *helpers]]
    costs.extend(c.get("reported_usd") for c in decisions)
    partial = sum(x for x in costs if isinstance(x, (float, int)))
    missing = sum(not isinstance(x, (float, int)) for x in costs)
    return {
        "cost": {
            "base_usd": None if missing else round(partial, 9),
            "known_usd": round(partial, 9),
            "unknown_calls": missing,
        },
        "planner": totals(planner),
        "decisions": totals(decisions),
        "helpers": totals(helpers),
        "total": totals([*planner, *decisions, *helpers]),
    }


def report(records: Iterable[dict]) -> None:
    """Print counts without exposing transcripts, screen text or model answers."""
    for record in records:
        if record.get("kind") != "voice":
            continue
        data = record["data"]
        total = data.get("usage", {}).get("total")
        prefix = f"{record['started_at']} {data.get('planner', 'local')} {data.get('outcome', 'unknown')}"
        if not total:
            print(prefix, "usage unavailable")
            continue
        counts = []
        for field in TOKEN_FIELDS:
            unknown = total["missing"].get(field, 0)
            value = str(total[field])
            if unknown:
                value = "?" if unknown == total["calls"] else value + "+"
            counts.append(f"{field}={value}")
        print(prefix, f"calls={total['calls']}", f"images={total['images']}", *counts)


if __name__ == "__main__":
    import fileinput
    import json

    with fileinput.input() as lines:
        report(json.loads(line) for line in lines if line.strip())
