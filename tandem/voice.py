"""Persistent local voice navigation on Omarchy. Run python -m tandem.voice --help."""

import argparse
import asyncio
import json
import os
import signal
import subprocess
import tempfile
from array import array
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, suppress
from pathlib import Path
from time import perf_counter
from typing import Any

from freefall.audio.sources import read_wav
from freefall.audio.utterance import is_stop
from freefall.audio.vad import EnergyVAD
from freefall.providers import chatgpt
from freefall.safety.killswitch import KillSwitch
from tandem.eval.planner import DEEPSEEK, TERRA, Terra
from tandem.eval.traces import recording
from tandem.intent import REQUEST, STOP, app_names, interpret_request, navigation_plan, normalize_voice
from tandem.omarchy import destination, navigate

MODEL = "parakeet-unified-en-0.6b-Q8_0.gguf"
CHUNK = 640  # 20 ms, 16 kHz mono signed 16-bit PCM
PAUSE_MS = 420


def parakeet_path() -> Path:
    hub = Path(os.environ.get("HF_HUB_CACHE", Path.home() / ".cache/huggingface/hub"))
    repo = hub / "models--handy-computer--parakeet-unified-en-0.6b-gguf"
    files = [p for p in repo.glob(f"snapshots/*/{MODEL}") if p.is_file()]
    if not files:
        raise FileNotFoundError(f"Install {MODEL} in Handy first")
    return max(files, key=lambda p: p.stat().st_mtime)


async def audio_chunks(wav: Path | None) -> AsyncGenerator[bytes, None]:
    if wav:
        pcm, rate = read_wav(wav)
        if rate != 16000:
            raise ValueError("Expected a 16 kHz WAV")
        pcm += bytes(32000)
        for i in range(0, len(pcm), CHUNK):
            yield pcm[i : i + CHUNK]
        return
    proc = await asyncio.create_subprocess_exec(
        "parec",
        "--raw",
        "--client-name=Tandem",
        "--format=s16le",
        "--channels=1",
        "--rate=16000",
        "--latency-msec=40",
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdout
    try:
        while True:
            yield await proc.stdout.readexactly(CHUNK)
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
        await proc.communicate()


def report(message: str, notify: bool) -> None:
    print(message, flush=True)
    if notify:
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(["notify-send", "-a", "Tandem", "-t", "2400", "Tandem", message], check=False, timeout=3)


def save_voice(data: dict[str, Any]) -> None:
    with recording("voice", **data):
        pass


class VoiceSession:
    def __init__(self, *, live: bool, planner: str, terra: Terra | None, notify: bool):
        self.live = live
        self.planner = planner
        self.terra = terra
        self.notify = notify
        self.names = app_names()
        self.stop = KillSwitch()

    async def handle(self, transcript: str, stt_ms: int, replay: bool) -> None:
        text = normalize_voice(transcript)
        start = perf_counter()
        steps: list[dict[str, Any]] = []
        record: dict[str, Any] = dict(
            transcript=transcript,
            source="wav" if replay else "microphone",
            model=MODEL,
            live=self.live,
            stt_ms=stt_ms,
            pause_ms=PAUSE_MS,
            steps=steps,
            planner="local",
            outcome="interrupted",
        )
        try:
            actions = navigation_plan(text, self.names)
            if not actions and self.planner:
                record.update(planner=self.planner, effort="low")
                actions = await interpret_request(text, self.names, self.planner, self.terra)
            record["plan"] = actions
            if not actions:
                record["outcome"] = "unresolved"
                if "email" in text and "email" not in self.names:
                    report(
                        "Which email app? Say “Open Google Mail”, “Open Proton Mail” or “Open Outlook”.", self.notify
                    )
                else:
                    report("No matching destination. Try “Open my calendar”.", self.notify)
                return
            for label in actions:
                step: dict[str, Any] = {}
                steps.append(step)
                step["start_ms"] = round((perf_counter() - start) * 1000)
                await navigate(destination(label), self.stop, self.live, step)
            record["outcome"] = "verified" if self.live else "dry-run"
            report(("Verified " if self.live else "Would open ") + " → ".join(actions), self.notify)
        except Exception as exc:
            record.update(outcome="failed", error=type(exc).__name__)
            report(f"Stopped this request. {exc}", self.notify)
        finally:
            record["total_after_detection_ms"] = stt_ms + round((perf_counter() - start) * 1000)
            # The session can take the next command while rclone uploads this one.
            asyncio.get_running_loop().run_in_executor(None, save_voice, record)

    async def listen(self, chunks: AsyncIterator[bytes], transcribe: Callable[[bytes], str], *, replay: bool) -> None:
        vad = EnergyVAD(hangover_ms=PAUSE_MS)
        pending: asyncio.Task[None] | None = None
        try:
            async for chunk in chunks:
                for event in vad.feed(chunk, emit_speech=False):
                    if event.kind != "end":
                        continue
                    if len(event.pcm) >= vad.max_utterance_s * 32000:
                        report("Request too long. Please repeat in a shorter phrase.", self.notify)
                        continue
                    start = perf_counter()
                    transcript = await asyncio.to_thread(transcribe, event.pcm)
                    stt_ms = round((perf_counter() - start) * 1000)
                    text = normalize_voice(transcript)
                    if replay:
                        print(json.dumps(dict(transcript=transcript, stt_ms=stt_ms)))
                    if text in STOP or is_stop(text):
                        self.stop.trigger("voice stop")
                        return
                    if not REQUEST.fullmatch(text) and not (
                        self.planner and transcript.lower().startswith(("tandem", "hey tandem"))
                    ):
                        continue
                    if pending and not pending.done():
                        report("Still working. Please repeat that request.", self.notify)
                        continue
                    pending = asyncio.create_task(self.handle(transcript, stt_ms, replay))
                    if replay:
                        await pending
        finally:
            self.stop.trigger("listener closed")
            if pending:
                pending.cancel()
                with suppress(asyncio.CancelledError):
                    await pending


async def run_voice(args: argparse.Namespace) -> None:
    import transcribe_cpp

    with (
        tempfile.TemporaryDirectory() as work,
        transcribe_cpp.Model(parakeet_path()) as model,
        model.session() as speech,
    ):
        terra = None
        if args.planner == "terra":
            terra = Terra(TERRA, effort="low", codex_bin=chatgpt.find_codex(), workdir=work)
        planner = {"local": "", "terra": TERRA, "go": DEEPSEEK}[args.planner]
        session = VoiceSession(live=args.live, planner=planner, terra=terra, notify=args.notify)

        def transcribe(pcm: bytes) -> str:
            samples = array("f", (x / 32768 for x in array("h", pcm)))
            return speech.run(samples).text.strip()

        task = asyncio.current_task()
        assert task
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        try:
            async with aclosing(audio_chunks(args.wav)) as chunks:
                report("Listening" + (" · live" if args.live else " · dry run"), args.notify)
                await session.listen(chunks, transcribe, replay=bool(args.wav))
        finally:
            report("Listening off", args.notify)
            if terra:
                await chatgpt.close_all()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", type=Path, help="Replay 16 kHz WAV instead of using the default microphone")
    parser.add_argument("--live", action="store_true", help="Allow guarded app and workspace switches")
    parser.add_argument(
        "--planner",
        choices=["local", "terra", "go"],
        default="local",
        help="Optional low-effort fallback for unresolved commands",
    )
    parser.add_argument("--notify", action="store_true", help="Show desktop notifications")
    args = parser.parse_args()
    try:
        asyncio.run(run_voice(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except Exception as exc:
        report(f"Voice unavailable. {exc}", args.notify)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
