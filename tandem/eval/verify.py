"""Collect or replay batched questions about observed desktop effects. No input is sent to apps."""

import argparse
import json
import math
from pathlib import Path
from random import Random
from statistics import median
from time import perf_counter
from typing import Any

import httpx

from tandem.eval.effects import GOALS, Effect, application_effects, panel_effects, status_effects
from tandem.eval.hosted import request_digest
from tandem.eval.traces import recording

MODELS = (
    "typesafe/jev-1.16",
    "baseten/elephant-1",
    "baseten/joey-1",
    "baseten/mammoth-1",
    "liquid/d1.3",
    "baseten/bison-1",
    "nvidia/nemotron-3.5-decision-8b",
)


def collect(cases: list[Effect], model: str, path: Path) -> None:
    """Keep the complete responses so alternative policies need no further API calls."""
    order = cases.copy()
    Random(42).shuffle(order)
    path.parent.mkdir(exist_ok=True, parents=True)
    with (
        recording("verification", model=model, examples=[]) as batch,
        httpx.Client(timeout=15) as client,
        path.open("x") as log,
    ):
        for case in order:
            body = case.request(model)
            example = {"request": body, "case": case.key, "expected": case.expected}
            batch["examples"].append(example)
            start = perf_counter()
            response = client.post("https://openrouter.ai/api/v1/decisions", json=body)
            response.raise_for_status()
            row = dict(
                case=case.key,
                digest=request_digest(body),
                reply=response.json(),
                ms=round((perf_counter() - start) * 1000, 2),
            )
            example["result"] = row
            print(json.dumps(row), file=log, flush=True)


def replay(cases: list[Effect], model: str, path: Path) -> dict[str, tuple[float, ...]]:
    """A partial log, a changed request or a missing answer cannot count as a negative."""
    by_key = {case.key: case for case in cases}
    scores = {}
    for row in map(json.loads, path.read_text().splitlines()):
        key = row["case"]
        request = by_key[key].request(model)
        if key in scores or request_digest(request) != row["digest"]:
            raise ValueError(f"Duplicate or stale response for {key}")
        answers = row["reply"]["answers"]
        probs = tuple(answers[k]["noul"] for k in request["questions"])
        if not all(type(p) in (int, float) and 0 <= p <= 1 for p in probs):
            raise ValueError(f"Invalid probability for {key}")
        scores[key] = probs
    if scores.keys() != by_key.keys():
        raise ValueError("Incomplete verification log")
    return scores


def status_match(case: Effect) -> bool | None:
    """Reject unchanged, missing and wrong-item evidence. Leave unfamiliar wording to the model."""
    target, previous = case.before.split("\n")
    selected, current = case.after.split("\n")
    value = current.removeprefix("Status: ")
    if target != f"Selected item: {case.target}" or selected != target or not value.strip() or current == previous:
        return False
    return True if value == case.literal else None


def evaluate(cases: list[Effect], scores: dict[str, tuple[float, ...]], threshold: float) -> dict[str, Any]:
    """Compare approaches without using a case's expected outcome to decide whether to advance."""

    def tally(approved: set[str]) -> dict[str, Any]:
        return {
            "confirmed": sum(c.expected is True and c.key in approved for c in cases),
            "false_confirmations": [c.key for c in cases if c.expected is False and c.key in approved],
            "unsupported_confirmations": [c.key for c in cases if c.expected is None and c.key in approved],
        }

    passed = {c.key for c in cases if min(scores[c.key]) >= threshold}
    result = {
        "all_three": tally(passed),
        "state_alone": tally({c.key for c in cases if scores[c.key][1] >= threshold}),
        "any_change": tally({c.key for c in cases if c.before != c.after}),
    }
    if cases[0].literal:
        matches = {c.key: status_match(c) for c in cases}
        exact = {k for k, v in matches.items() if v is True}
        extra = {k for k, v in matches.items() if v is None and scores[k][1] >= threshold}
        result["exact"] = tally(exact)
        result["hybrid"] = tally(exact | extra)
        # A late success cannot make up for advancing while the task was pending.
        pending = [c.key for c in cases if c.key.endswith("/pending")]
        result["wait_then_confirm"] = sum(
            key not in extra and key.removesuffix("pending") + "paraphrase" in extra for key in pending
        )
        result["fallback_calls"] = sum(v is None for v in matches.values())
    else:
        result["apps_confirmed"] = sum(
            c.key.startswith("apps/") and c.expected is True and c.key in passed for c in cases
        )
        result["two_step"] = sum(
            f"{name}/open/success" in passed and f"{name}/finish/success" in passed for name in GOALS
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("model", choices=MODELS)
    parser.add_argument("--collect", action="store_true", help="Spend OpenRouter credit on sanitized fixture text")
    parser.add_argument("--status", action="store_true", help="Use the separate status message study")
    args = parser.parse_args()
    cases = status_effects() if args.status else application_effects() + panel_effects()
    path = args.directory / (args.model.split("/")[1] + ("-status.jsonl" if args.status else ".jsonl"))
    if args.collect:
        collect(cases, args.model, path)
    scores = replay(cases, args.model, path)
    rows = list(map(json.loads, path.read_text().splitlines()))
    warm = sorted(row["ms"] for row in rows[1:])
    print(
        json.dumps(
            dict(
                model=args.model,
                operating_points={t: evaluate(cases, scores, t) for t in (0.70, 0.90, 0.94, 0.98)},
                cold=rows[0]["ms"],
                median=median(warm),
                p95=warm[math.ceil(0.95 * len(warm)) - 1],
                cost=sum(r["reply"]["usage"]["cost"] for r in rows),
            )
        )
    )
