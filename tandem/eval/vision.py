"""Replay isolated Omarchy screenshots, with one persistent session per workflow."""

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from time import perf_counter

from freefall.providers._http import aclose_all
from freefall.types import Frame
from tandem.desktop import GoPlanner
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.fireworks import FIREWORKS, FireworksPlanner
from tandem.pi_planner import PiRpcPlanner
from tandem.stream_planner import StatelessStreamPlanner
from tandem.usage import token_counts

BASE = FIREWORKS.removesuffix("-ultrafast")
ROUTES = {
    "pi": f"openai/{TERRA}",
    "go": DEEPSEEK,
    "go-fast": DEEPSEEK + "-fast",
    "standard": f"accounts/fireworks/models/{BASE}",
    "flex": f"accounts/fireworks/routers/{BASE}-flex",
    "ultrafast": f"accounts/fireworks/routers/{FIREWORKS}",
}
SYSTEM = "Read the latest desktop screenshot. Respond with the requested value only, no punctuation or explanation."
WORKFLOWS = {
    "menu": (
        "What menu row is highlighted by the brighter rectangle? Return its label, or none if closed.",
        ["none", "About", "Apps", "Appearance", "Theme", "none"],
    ),
    "focus": (
        "Read the workspace word on the terminal banner. Return its number in digits.",
        ["1", "3", "3", "2", "2"],
    ),
    "app": (
        "What value does the calculator display? If no calculator is visible return none.",
        ["none", "0", "42", "42"],
    ),
}


TARGETS = {
    "menu": [
        ("Screensaver", (408, 233, 616, 273)),
        ("Appearance", (408, 233, 616, 273)),
        ("Setup", (408, 318, 616, 358)),
        ("Font", (408, 275, 616, 315)),
    ],
    "app": [
        ("4", (538, 386, 641, 450)),
        ("multiply", (883, 309, 986, 374)),
        ("equals", (883, 539, 986, 603)),
    ],
}


def cases():
    for task, (prompt, answers) in WORKFLOWS.items():
        yield task, [(i, prompt, value) for i, value in enumerate(answers)]
    for task, targets in TARGETS.items():
        yield (
            task + "-click",
            [
                (
                    i,
                    f"Locate {label} on the 1024x640 screenshot. Return only X Y in pixels at its center, origin top left.",
                    box,
                )
                for i, (label, box) in enumerate(targets, 1)
            ],
        )


def correct(answer, expected):
    if isinstance(expected, str):
        return answer.casefold() == expected.casefold()
    try:
        x, y = map(int, answer.split())
    except ValueError:
        return False
    left, top, right, bottom = expected
    return left <= x < right and top <= y < bottom


def screenshot(task: str, index: int) -> Frame:
    name = task.removesuffix("-click")
    path = Path(__file__).with_name("replays") / "vision" / f"{name}-{index}.jpg"
    return Frame(path.read_bytes(), 1024, 640, index)


async def collect(route: str, output: Path, repeat: int):
    model = ROUTES[route]
    with tempfile.TemporaryDirectory() as work, output.open("x") as log:
        if route == "pi":
            planner = PiRpcPlanner(model=model, thinking="low", cwd=work)
        elif route.startswith("go"):
            planner = StatelessStreamPlanner(GoPlanner(model=model, vision=True))
        else:
            planner = StatelessStreamPlanner(FireworksPlanner(model=model, vision=True))
        try:
            for trial in range(repeat):
                for task, steps in cases():
                    planner.reset()
                    for i, prompt, expected in steps:
                        frame = screenshot(task, i)
                        start = perf_counter()
                        lines = planner.stream_turn(prompt, system_prompt=SYSTEM, frame=frame)
                        answer = " ".join([line async for line in lines]).strip()
                        ms = round((perf_counter() - start) * 1000)
                        metrics = planner.last_metrics
                        row = dict(
                            route=route,
                            model=model,
                            trial=trial,
                            task=task,
                            step=i,
                            prompt=prompt,
                            answer=answer,
                            expected=expected,
                            correct=correct(answer, expected),
                            ms=ms,
                            images=metrics.images,
                            usage=token_counts(metrics),
                        )
                        print(json.dumps(row), file=log, flush=True)
        finally:
            if isinstance(planner, PiRpcPlanner):
                await planner.close()
            await aclose_all()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=ROUTES)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    asyncio.run(collect(args.route, args.output, args.repeat))
