"""Run desktop cases through the streaming planner without executing any commands."""

import argparse
import asyncio
import json
from pathlib import Path
from statistics import median

from freefall.providers._http import aclose_all
from tandem.eval.desktop import cases, score
from tandem.fireworks import FIREWORKS, FireworksPlanner
from tandem.stream_planner import StatelessStreamPlanner


async def collect(output: Path) -> None:
    rows = []
    planner = StatelessStreamPlanner(FireworksPlanner())
    with output.open("x") as log:
        for task, (prompt, _) in cases().items():
            planner.reset()
            lines = planner.stream_turn(prompt, system_prompt="Return only the requested JSON.")
            answer = "\n".join([line async for line in lines])
            row = dict(task=task, model=FIREWORKS, effort="low", answer=answer, ms=planner.last_metrics.turn_ms)
            rows.append(row)
            print(json.dumps(row), file=log, flush=True)
    print("Actions, pairs, deferrals:", score(rows), "median ms:", median(int(r["ms"]) for r in rows))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", required=True, type=Path)
    try:
        await collect(parser.parse_args().collect)
    finally:
        await aclose_all()


if __name__ == "__main__":
    asyncio.run(main())
