"""Compatibility CLI for the streamed desktop comparison."""

import argparse
import asyncio
from pathlib import Path
from tandem.eval.desktop import collect
from tandem.eval.planner import TERRA
from tandem.fireworks import FIREWORKS_STANDARD

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", required=True, type=Path)
    parser.add_argument("--planner", choices=["fireworks", "pi-terra"], default="fireworks")
    args = parser.parse_args()
    asyncio.run(collect(TERRA if args.planner == "pi-terra" else FIREWORKS_STANDARD, "low", args.collect))
