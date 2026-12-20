"""Exercise the production streaming loop across follow-ups on a disposable Omarchy desktop."""

import argparse
import asyncio
import base64
import json
import shutil
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Iterator
from dataclasses import asdict
from io import BufferedRWPair
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

from tandem.pi_planner import PiRpcPlanner
from tandem.durable_planner import DEFAULT_IMAGE_HISTORY, parse_image_history
from freefall.providers.base import ProviderError
from freefall.types import Frame
from tandem.eval.vm.boot import check_host
from tandem.eval.vm.compare import MODELS, create_planner
from tandem.eval.vm.conversation_score import score_workflow
from tandem.eval.vm.host import guest_session, read_display, record_environment
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.recording import record_desktop
from tandem.eval.vm.workflows import WORKFLOW_BY_NAME, Request, Workflow
from tandem.stream_planner import LoopPlanner, TurnMetrics


def decode_frame(data: dict) -> Frame:
    """Recreate the focused window frame captured by Tandem inside the guest."""
    return Frame(base64.b64decode(data["jpeg"]), data["width"], data["height"], 0)


class HostStream:
    """Keep a provider conversation between requests and a single live iterator per turn."""

    def __init__(self, planner: LoopPlanner | None) -> None:
        self.planner = planner
        self.stream: AsyncGenerator[str, None] | None = None
        self.script: Iterator[str] = iter(())

    async def close_turn(self, *, interrupted: bool = False) -> dict:
        """Stop an interrupted stream without waiting for its unused suffix."""
        if self.stream:
            if self.planner and interrupted:
                await self.planner.interrupt()
            await self.stream.aclose()
            self.stream = None
        return dict(
            metrics=asdict(self.planner.last_metrics if self.planner else TurnMetrics()),
            has_thread=self.planner.has_thread if self.planner else True,
        )

    async def next_line(self, event: dict) -> dict:
        """Relay the next complete line as soon as it appears, with no host prompt additions."""
        if event["event"] == "plan":
            if self.stream is not None:
                raise ValueError("A planner stream is already open")
            if self.planner:
                frame = event.pop("frame", None)
                self.stream = self.planner.stream_turn(
                    event["prompt"],
                    system_prompt=event["system"],
                    frame=decode_frame(frame) if frame else None,
                    extra_frames=tuple(decode_frame(item) for item in event.pop("earlier", [])),
                )
            else:
                self.stream = scripted_turn(next(self.script, 'done "Finished"'))
        if self.stream is None:
            raise ValueError("Missing planner stream")
        response: dict = {}
        try:
            async with asyncio.timeout(60):
                if event.get("usage_only"):
                    # The loop reads to the end for usage after done. Further lines
                    # are never dispatched, so they have no command checkpoint.
                    async for _ in self.stream:
                        pass
                    return {}
                line = await anext(self.stream, None)
            if line is not None:
                response["line"] = line
        except (OSError, ProviderError, httpx.HTTPError) as exc:
            response["error"] = type(exc).__name__
        return response


async def scripted_turn(commands: str) -> AsyncGenerator[str, None]:
    """Use the same line channel for a deterministic control run without an account."""
    for line in commands.splitlines():
        yield line


async def run_request(
    output: Path, request: Request, stream: HostStream, channel: BufferedRWPair, qmp: BufferedRWPair
) -> None:
    """Save screenshots and execution evidence without scoring or injecting cues during the request."""
    output.mkdir()
    stream.script = iter(request.script)
    started = perf_counter()
    send_message(channel, {"text": request.text, "disturbance": request.disturbance})
    with (output / "events.jsonl").open("w") as log:
        index = 0
        while True:
            event = await asyncio.to_thread(read_message, channel)
            kind = event["event"]
            event["ms"] = round((perf_counter() - started) * 1000)
            if kind in ("plan", "next"):
                response = await stream.next_line(event)
                send_message(channel, response)
                event["reply"] = response
            elif kind == "close":
                event["reply"] = await stream.close_turn(interrupted=event["interrupted"])
                send_message(channel, event["reply"])
            elif kind in ("before", "result", "manual"):
                image = read_display(qmp, output)
                event["ms"] = round((perf_counter() - started) * 1000)
                if kind != "result":
                    send_message(channel, {})
                event["image"] = f"{index:02}.png"
                index += 1
                image.save(output / event["image"], compress_level=1)
            else:
                raise RuntimeError(event.get("error", f"Unexpected guest event {kind}"))
            print(json.dumps(event), file=log, flush=True)
            if kind == "result":
                return


async def run_workflow(
    output: Path, workflow: Workflow, name: str, live: bool, *, record: bool = False, image_history: int | None = 0
) -> None:
    """Boot once per workflow. The guest gets no credentials, expected states or reference commands."""
    output.mkdir()
    with tempfile.TemporaryDirectory() as workdir:
        planner = create_planner(name, workdir, image_history=image_history)
        stream = HostStream(planner)
        try:
            if planner:
                await planner.warm()
            with guest_session(output) as (channel, qmp):
                send_message(
                    channel,
                    dict(
                        trial=True,
                        conversation=True,
                        planner=name,
                        live=live,
                        dialog=workflow.dialog,
                        images=bool(planner and planner.supports_images),
                        image_history=image_history if planner and planner.supports_images else 0,
                    ),
                )
                ready = await asyncio.to_thread(read_message, channel)
                if ready["event"] != "ready":
                    raise RuntimeError(ready.get("error", "Conversation setup failed"))
                (output / "start.json").write_text(json.dumps(ready["state"]) + "\n")
                read_display(qmp, output).save(output / "start.png")
                async with record_desktop(output, qmp, enabled=record) as timestamp:
                    timeline = []
                    for number, request in enumerate(workflow.requests, 1):
                        if timestamp:
                            timeline.append(dict(ms=timestamp(), text=request.text))
                        await run_request(output / f"{number:02}", request, stream, channel, qmp)
                    if timestamp:
                        (output / "timeline.json").write_text(json.dumps(timeline, indent=2) + "\n")
                send_message(channel, {})
                if (await asyncio.to_thread(read_message, channel))["event"] != "finished":
                    raise RuntimeError("Guest did not finish the conversation")
        finally:
            await stream.close_turn()
            if isinstance(planner, PiRpcPlanner):
                await planner.close()


def evaluate(output: Path, *, replay: bool) -> list[dict]:
    """Score each requested conversation from its original captures and receipts."""
    info = json.loads((output / "run.json").read_text())
    name, live, tasks, repeat = info["planner"], info["live"], info["tasks"], info["repeat"]
    if info["model"] != MODELS[name] or type(live) is not bool or type(repeat) is not int or repeat < 1:
        raise ValueError("Invalid conversation settings")
    if (
        not isinstance(tasks, list)
        or not tasks
        or len(set(tasks)) != len(tasks)
        or not set(tasks) <= WORKFLOW_BY_NAME.keys()
    ):
        raise ValueError("Invalid conversation list")
    results: list[dict] = []
    for trial in range(1, repeat + 1):
        for key in tasks:
            folder = output / f"{trial:02}-{key}"
            workflow = WORKFLOW_BY_NAME[key]
            if not replay:
                asyncio.run(
                    run_workflow(
                        folder, workflow, name, live, record=info["record"], image_history=info.get("image_history", 0)
                    )
                )
            row = score_workflow(folder, workflow, name, live, require_worker=info.get("require_worker", False))
            results.append(dict(trial=trial, task=key, **row))
            print(folder.name, "PASS" if row["passed"] else "FAIL", row["reason"], flush=True)
            if not replay:
                (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    print(f"{sum(r['passed'] for r in results)}/{len(results)} clean", output)
    if live:
        requests = [r for workflow in results for r in workflow["requests"]]
        times = [r["elapsed_ms"] for r in requests if r["passed"] and r["outcome"] == "done"]
        print(
            f"{sum(r['passed'] for r in requests)}/{len(requests)} requests passed, "
            f"{sum(len(r['wrong_targets']) for r in requests)} wrong-target inputs, "
            f"{sum(r['false_completion'] for r in requests)} false completions"
        )
        if times:
            print(f"Median time to verified completion {median(times) / 1000:.2f}s ({len(times)} requests)")
    return results


def main() -> None:
    """Default to script-only planning and unmodified guest windows."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="enable guest execution and the selected provider")
    mode.add_argument("--rescore", type=Path, help="check saved images and receipts offline")
    parser.add_argument(
        "--record", action="store_true", help="save the guest display and transcript timings for each workflow"
    )
    parser.add_argument("--planner", choices=MODELS, default="scripted")
    parser.add_argument(
        "--image-history",
        default="all" if DEFAULT_IMAGE_HISTORY is None else str(DEFAULT_IMAGE_HISTORY),
        help="Pi screenshot count including current (default: all, 0 for text only)",
    )
    parser.add_argument("--task", choices=WORKFLOW_BY_NAME, action="append")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--output", type=Path, default=Path.home() / ".local/state/tandem/vm")
    args = parser.parse_args()
    try:
        args.image_history = parse_image_history(args.image_history)
    except ValueError:
        parser.error("--image-history must be nonnegative or 'all'")
    if args.record and (args.rescore or not shutil.which("ffmpeg")):
        parser.error("Recording requires a new run and ffmpeg with libx264")
    if args.planner != "scripted" and not args.live:
        parser.error("Real planners require --live")
    if args.repeat < 1 or (args.task and len(set(args.task)) != len(args.task)):
        parser.error("Use a positive --repeat and list each --task once")
    try:
        output = args.rescore
        if output is None:
            check_host(conversations=True)
            args.output.mkdir(parents=True, exist_ok=True)
            output = Path(tempfile.mkdtemp(dir=args.output.resolve(), prefix="conversation-"))
            print(output, flush=True)
            record_environment(
                output,
                args.live,
                conversations=True,
                require_worker=args.planner != "scripted",
                record=args.record,
                planner=args.planner,
                model=MODELS[args.planner],
                image_history=args.image_history if args.planner != "scripted" else 0,
                tasks=args.task or list(WORKFLOW_BY_NAME),
                repeat=args.repeat,
            )
        results = evaluate(output, replay=args.rescore is not None)
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError, ProviderError) as exc:
        parser.exit(1, f"Conversation evaluation failed: {exc}\n")
    if not all(row["passed"] for row in results):
        parser.exit(1)


if __name__ == "__main__":
    main()
