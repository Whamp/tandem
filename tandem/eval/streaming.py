"""Run desktop cases through the streaming planner without executing any commands."""

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from statistics import median

from freefall.providers._http import aclose_all
from tandem.eval.desktop import cases, score
from tandem.fireworks import FIREWORKS, FireworksPlanner
from tandem.pi_planner import PiRpcPlanner
from tandem.stream_planner import LoopPlanner, StatelessStreamPlanner
from tandem.usage import token_counts


async def collect(output: Path, planner: LoopPlanner, model: str) -> None:
    rows: list[dict] = []
    with output.open("x") as log:
        for task, (prompt, _) in cases().items():
            planner.reset()
            lines = planner.stream_turn(prompt, system_prompt="Return only the requested JSON.")
            answer = "\n".join([line async for line in lines])
            row = dict(
                task=task,
                model=model,
                effort="low",
                answer=answer,
                usage=token_counts(planner.last_metrics),
                ms=planner.last_metrics.turn_ms,
            )
            rows.append(row)
            print(json.dumps(row), file=log, flush=True)
    print("Actions, pairs, deferrals:", score(rows), "median ms:", median(int(r["ms"]) for r in rows))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", required=True, type=Path)
    parser.add_argument("--planner", choices=["fireworks", "pi-terra"], default="fireworks")
    args = parser.parse_args()
    if args.planner == "pi-terra":
        with tempfile.TemporaryDirectory() as work:
            pi = PiRpcPlanner(model="openai/gpt-6.1-terra", thinking="low", cwd=work)
            try:
                await collect(args.collect, pi, pi.name)
            finally:
                await pi.close()
    else:
        try:
            await collect(args.collect, StatelessStreamPlanner(FireworksPlanner()), FIREWORKS)
        finally:
            await aclose_all()


if __name__ == "__main__":
    asyncio.run(main())
