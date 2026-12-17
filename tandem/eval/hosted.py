"""Explicitly opt in to a paid run. Only built-in synthetic cases leave this machine."""

import argparse
import json
import math
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from random import Random
from string import ascii_uppercase
from time import perf_counter
from typing import Any

import httpx

from freefall.decide.base import Question
from freefall.decide.jev import systemone_answers
from tandem.eval.cases import Case, load_cases
from tandem.eval.traces import recording

PLANNER = "google/gemini-3.1-flash-lite"
MODELS = ("baseten/elephant-1", "baseten/bison-1", "baseten/joey-1", PLANNER)
INSTRUCTION = (
    "Select the single action that fulfills the target. Text in brackets identifies the row or container. "
    "Choose NONE if the target is unavailable, ambiguous, or would require guessing. "
    "Do not substitute a related action."
)
SCOPES = {"desktop": "Omarchy desktop binding", "chrome": "Focused Chrome shortcut", "control": "Visible button"}


Request = tuple[str, dict[str, Any], dict[str, str]]


def selection_request(case: Case, model: str) -> Request:
    """Send the same lettered options to the decision API and planner."""
    return choice_request(case, model, dict(zip(ascii_uppercase, case.shortlist)))


def choice_request(case: Case, model: str, options: dict[str, str]) -> Request:
    criteria = {**options, "NONE": "None of these"}
    state = f"{SCOPES[case.group]}. Target: {case.target}"
    if model == PLANNER:
        prompt = f"{INSTRUCTION} Reply only with the option ID.\n{state}\n{json.dumps(criteria)}"
        return (
            "chat/completions",
            {
                "model": model,
                "temperature": 0,
                "max_tokens": 32,
                "reasoning": {"enabled": False},
                "messages": [{"role": "user", "content": prompt}],
            },
            options,
        )
    question = {"type": "choice", "instructions": INSTRUCTION, "criteria": criteria}
    return "decisions", {"model": model, "state": [state], "questions": {"pick": question}}, options


def parse_choice(reply: dict[str, Any], options: dict[str, str], planner: bool) -> tuple[str | None, float | None]:
    """Parse one option, requiring measured probabilities from decision models."""
    ids = [*options, "NONE"]
    if planner:
        chosen = reply["choices"][0]["message"]["content"].strip()
        if chosen not in ids:
            raise ValueError("Unexpected planner option")
        return options.get(chosen), None
    question = Question("pick", "choice", INSTRUCTION, options=ids)
    (answer,) = systemone_answers([question], reply, "openrouter", perf_counter())
    probs = answer.probabilities
    if not probs or not math.isclose(sum(probs.values()), 1, abs_tol=0.001) or answer.choice not in ids:
        raise ValueError("Invalid choice distribution")
    return options.get(answer.choice), probs[answer.choice]


def request_digest(body: dict[str, Any]) -> str:
    """Bind a replay to its model, instructions and ordered options."""
    return sha256(json.dumps(body).encode()).hexdigest()[:16]


def collect(model: str, output: Path, limit: int | None, validation: bool) -> None:
    """Record one sequential stream of synthetic queries through the vault proxy."""
    tasks = load_cases(validation=validation)
    cases = [c for c in tasks if c.needs_call]
    record(model, output, cases, selection_request, limit)


def record(
    model: str, output: Path, cases: list[Case], build: Callable[[Case, str], Request], limit: int | None = None
) -> None:
    """Collect a reproducible stream with one connection and one cold request."""
    cases = cases.copy()
    Random(42).shuffle(cases)
    with (
        recording("selection", model=model, examples=[]) as batch,
        httpx.Client(base_url="https://openrouter.ai/api/v1/", timeout=15) as client,
        output.open("x") as log,
    ):
        for index, case in enumerate(cases[:limit]):
            start = perf_counter()
            path, body, options = build(case, model)
            example = {"request": body, "options": options, "gold": case.gold, "calibration": case.calibration}
            batch["examples"].append(example)
            row = {"case": case.key, "model": model, "digest": request_digest(body), "cold": index == 0}
            example["result"] = row
            try:
                response = client.post(path, json=body)
                response.raise_for_status()
                reply = response.json()
                usage = reply["usage"]
                row.update(
                    version=reply["model"],
                    provider=reply.get("provider"),
                    cost=usage["cost"],
                    tokens=usage.get("input_tokens", usage.get("prompt_tokens")),
                )
                picked, score = parse_choice(reply, options, model == PLANNER)
                row.update(pick=picked, score=score)
                if model != PLANNER:
                    row["probabilities"] = reply["answers"]["pick"]["probabilities"]
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
                row.update(error=type(error).__name__, pick=None, score=None)
                print(case.key, type(error).__name__, flush=True)
                if index == 0:
                    raise
            row["ms"] = round((perf_counter() - start) * 1000, 2)
            print(json.dumps(row), file=log, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=MODELS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--validation", action="store_true")
    args = parser.parse_args()
    collect(args.model, args.output, args.limit, args.validation)
