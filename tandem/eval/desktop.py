"""Score action and expected-state pairs separately from live execution."""

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from tandem.durable_planner import DurablePlanner
from tandem.fireworks import FIREWORKS_BY_ID
from tandem.usage import token_counts
from tandem.eval.planner import DEEPSEEK, EFFORTS, TERRA

DATA = Path(__file__).with_name("replays")


def cases() -> dict[str, tuple[str, list[str | None]]]:
    """Build prompts without exposing the answer key."""
    tasks = {}
    for app, suite in json.loads((DATA / "desktop.json").read_text()).items():
        for name, task, action, outcome in suite["cases"]:
            prompt = (
                f"App: {app}. Plan one action and the state that must be verified after it. "
                "Return only a JSON pair [exact action, exact new state] copied from the options. "
                "Return [null,null] if the action is unavailable or ambiguous.\n"
                f"Actions: {json.dumps(suite['actions'])}\nStates: {json.dumps(suite['outcomes'])}\nTask: {task}"
            )
            tasks[name] = (prompt, [action, outcome])
    return tasks


def score(rows: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Count correct actions, complete pairs and correct deferrals for one full run."""
    tasks = cases()
    if len(rows) != len(tasks) or {r["task"] for r in rows} != set(tasks):
        raise ValueError("Expected exactly one response per task")
    if len({(r["model"], r["effort"]) for r in rows}) != 1:
        raise ValueError("Mixed planner settings")
    actions = pairs = deferrals = 0
    for r in rows:
        gold = tasks[r["task"]][1]
        try:
            reply = json.loads(r.get("answer", ""))
        except json.JSONDecodeError:
            continue
        if gold[0] is None:
            deferrals += reply == gold
        elif isinstance(reply, list) and len(reply) == 2:
            actions += reply[0] == gold[0]
            pairs += reply == gold
    return actions, pairs, deferrals


async def collect(model: str, effort: str, output: Path, *, prompts: dict[str, str] | None = None) -> None:
    """Make one subscription call per task. Never execute the returned actions."""
    with tempfile.TemporaryDirectory() as workdir, output.open("x") as log:
        provider = "openai" if model == TERRA else "go"
        if model in FIREWORKS_BY_ID:
            provider = "fireworks"
        model_id = FIREWORKS_BY_ID.get(model, model)
        planner = DurablePlanner(provider, model_id, cwd=workdir, image_history=0, thinking=effort)
        try:
            await planner.warm()
            if prompts is None:
                prompts = {name: p for name, (p, _) in cases().items()}
            for task, prompt in prompts.items():
                start = perf_counter()
                planner.reset()
                lines = planner.stream_turn(prompt, system_prompt="Return only the requested JSON.")
                answer = "\n".join([line async for line in lines])
                usage = token_counts(planner.last_metrics)
                row = dict(
                    task=task,
                    model=model,
                    transport="pi-durable",
                    effort=effort,
                    answer=answer,
                    usage=usage,
                    ms=round(1000 * (perf_counter() - start), 1),
                )
                print(json.dumps(row), file=log, flush=True)
        finally:
            await planner.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=EFFORTS)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--collect", type=Path, help="Use the selected subscription and write a new file")
    args = parser.parse_args()
    if args.model is None:
        args.model = DEEPSEEK + "-fast" if args.collect and args.effort == "low" else DEEPSEEK
    if args.effort not in EFFORTS[args.model]:
        parser.error("Unsupported effort for selected planner")
    if args.collect:
        asyncio.run(collect(args.model, args.effort, args.collect))
    source = args.collect or DATA / "desktop-answers.jsonl"
    rows = [
        r
        for r in map(json.loads, source.read_text().splitlines())
        if (r["model"], r["effort"]) == (args.model, args.effort)
    ]
    actions, pairs, deferred = score(rows)
    print(
        args.model,
        args.effort,
        actions,
        "actions,",
        pairs,
        "pairs,",
        deferred,
        "deferrals,",
        median(r["ms"] for r in rows),
        "ms median",
    )
