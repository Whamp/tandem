"""Low-latency sentence-pipelined local Kokoro TTS with instant barge-in.

Splits replies into speakable sentences via `tandem.speakable`, synthesizes
each sentence to raw 24 kHz PCM16 through the local Kokoro HTTP service while
streaming audio into PipeWire (`pw-cat` or `paplay`), and cuts off playback
immediately on user barge-in.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic, perf_counter
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

from tandem.continuous import has_wake_phrase
from tandem.speakable import to_speakable_lines
from tandem.speech import is_stop_transcript

DEFAULT_TTS_URL = "http://127.0.0.1:8880/v1/audio/speech"
DEFAULT_TTS_VOICE = "af_sarah"
DEFAULT_TTS_SPEED = 1.08
SAMPLE_RATE = 24000
BYTES_PER_SAMPLE = 2
SENTENCE_PAUSE_MS = 180
WRITE_CHUNK_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE // 10  # 100 ms PCM slice
ECHO_TAIL_S = 0.30
ECHO_TRANSCRIPT_WINDOW_S = 1.80
ECHO_OVERLAP_THRESHOLD = 0.65

_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass
class SpeechOutputMetrics:
    """Timing and outcome telemetry for one spoken reply."""

    ttfa_ms: int | None = None
    total_ms: int = 0
    sentences: int = 0
    interrupted: bool = False
    error: str | None = None


class Speaker(Protocol):
    """Minimal contract for non-blocking spoken output with barge-in."""

    @property
    def speaking(self) -> bool: ...

    @property
    def in_echo_window(self) -> bool: ...

    def speak(self, text: str) -> None: ...

    def cancel(self) -> None: ...

    def is_probable_echo(self, transcript: str) -> bool: ...

    async def warm(self) -> bool: ...

    async def close(self) -> None: ...


SynthesizeFn = Callable[[str, str, float], Awaitable[bytes]]
PlayerFactory = Callable[[], Awaitable[asyncio.subprocess.Process]]


def _health_url(speech_url: str) -> str:
    parts = urlsplit(speech_url)
    return urlunsplit((parts.scheme, parts.netloc, "/health", "", ""))


def _player_command() -> list[str] | None:
    pw_cat = shutil.which("pw-cat")
    if pw_cat:
        return [
            pw_cat,
            "--playback",
            "--raw",
            "--rate",
            str(SAMPLE_RATE),
            "--channels",
            "1",
            "--format",
            "s16",
            "--latency",
            "30ms",
            "--media-role",
            "Communication",
            "-",
        ]
    paplay = shutil.which("paplay")
    if paplay:
        return [
            paplay,
            "--raw",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
            "--format=s16le",
            "--latency-msec=30",
        ]
    return None


def has_pipewire_aec() -> bool:
    """Return True when the default PipeWire audio source appears to use echo cancellation."""
    wpctl = shutil.which("wpctl")
    if not wpctl:
        return False
    try:
        proc = subprocess.run(
            [wpctl, "inspect", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    low = proc.stdout.lower()
    return "echo-cancel" in low or "echo_cancel" in low or "aec" in low


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


class KokoroSpeaker:
    """Sentence-pipelined local Kokoro TTS client with instant PipeWire barge-in."""

    def __init__(
        self,
        *,
        url: str | None = None,
        voice: str = DEFAULT_TTS_VOICE,
        speed: float = DEFAULT_TTS_SPEED,
        timeout_s: float = 20.0,
        synthesize: SynthesizeFn | None = None,
        player_factory: PlayerFactory | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.url = url or os.environ.get("TANDEM_TTS_URL") or os.environ.get("KOKORO_TTS_URL") or DEFAULT_TTS_URL
        self.voice = voice
        self.speed = speed
        self.timeout_s = timeout_s
        self._synthesize_override = synthesize
        self._player_factory = player_factory
        self._clock = clock

        self._client: httpx.AsyncClient | None = None
        self._task: asyncio.Task[None] | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._generation = 0
        self._speaking = False
        self._last_stopped_at = -1e9
        self._recent_spoken: deque[tuple[float, list[str]]] = deque(maxlen=12)
        self.available: bool = True
        self.last_metrics = SpeechOutputMetrics()

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def in_echo_window(self) -> bool:
        return self._speaking or (self._clock() - self._last_stopped_at <= ECHO_TAIL_S)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.timeout_s)
        return self._client

    async def warm(self) -> bool:
        """Probe the local Kokoro service health endpoint; fail softly if unavailable."""
        if self._synthesize_override is not None:
            self.available = True
            return True
        try:
            resp = await self._http().get(_health_url(self.url), timeout=1.0)
            self.available = resp.status_code == 200
        except (httpx.HTTPError, OSError):
            self.available = False
        return self.available

    async def _synthesize_sentence(self, line: str) -> bytes:
        if self._synthesize_override is not None:
            return await self._synthesize_override(line, self.voice, self.speed)
        resp = await self._http().post(
            self.url,
            json={
                "model": "kokoro",
                "input": line,
                "voice": self.voice,
                "speed": self.speed,
                "response_format": "pcm",
                "preprocess": False,
            },
        )
        resp.raise_for_status()
        return resp.content

    async def _spawn_player(self) -> asyncio.subprocess.Process:
        if self._player_factory is not None:
            return await self._player_factory()
        argv = _player_command()
        if not argv:
            raise FileNotFoundError("No PipeWire/PulseAudio playback binary found (expected pw-cat or paplay)")
        return await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

    def _kill_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            with suppress(OSError):
                proc.stdin.close()
        if proc.returncode is None:
            with suppress(ProcessLookupError, OSError):
                proc.terminate()

    def cancel(self) -> None:
        """Immediately stop active playback and cancel queued sentence synthesis."""
        was_active = self._speaking or (self._task is not None and not self._task.done())
        self._generation += 1
        self._kill_proc()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
        if self._speaking:
            self._speaking = False
            self._last_stopped_at = self._clock()
        if was_active:
            self.last_metrics.interrupted = True

    def speak(self, text: str) -> None:
        """Preprocess and start pipelined spoken playback without blocking the event loop."""
        if not self.available:
            return
        lines = to_speakable_lines(text)
        if not lines:
            return
        self.cancel()
        gen = self._generation
        self._speaking = True
        self._task = asyncio.create_task(self._run_utterance(gen, lines))

    def is_probable_echo(self, transcript: str) -> bool:
        """Return True if a transcript during or right after speech looks like self-echo."""
        if not transcript or is_stop_transcript(transcript) or has_wake_phrase(transcript):
            return False
        now = self._clock()
        if not self._speaking and (now - self._last_stopped_at) > ECHO_TRANSCRIPT_WINDOW_S:
            return False
        words = _words(transcript)
        if len(words) < 2:
            return False
        spoken_words: set[str] = set()
        for ts, tokens in self._recent_spoken:
            if now - ts <= 15.0:
                spoken_words.update(tokens)
        if not spoken_words:
            return False
        hits = sum(1 for w in words if w in spoken_words)
        return (hits / len(words)) >= ECHO_OVERLAP_THRESHOLD

    async def _run_utterance(self, gen: int, lines: list[str]) -> None:
        started = perf_counter()
        metrics = SpeechOutputMetrics(sentences=len(lines))
        self.last_metrics = metrics
        queue: asyncio.Queue[tuple[str, bytes] | None] = asyncio.Queue(maxsize=2)
        pause_pcm = bytes(SAMPLE_RATE * BYTES_PER_SAMPLE * SENTENCE_PAUSE_MS // 1000)

        async def producer() -> None:
            try:
                for line in lines:
                    if gen != self._generation:
                        return
                    pcm = await self._synthesize_sentence(line)
                    if gen != self._generation:
                        return
                    if pcm:
                        await queue.put((line, pcm))
            finally:
                with suppress(asyncio.CancelledError):
                    await queue.put(None)

        prod_task = asyncio.create_task(producer())
        proc: asyncio.subprocess.Process | None = None
        try:
            first_written = False
            while True:
                item = await queue.get()
                if item is None or gen != self._generation:
                    break
                line, pcm = item
                if proc is None:
                    proc = await self._spawn_player()
                    self._proc = proc
                if not first_written:
                    metrics.ttfa_ms = round((perf_counter() - started) * 1000)
                    first_written = True
                self._recent_spoken.append((self._clock(), _words(line)))
                assert proc.stdin is not None
                payload = pcm + pause_pcm
                for offset in range(0, len(payload), WRITE_CHUNK_BYTES):
                    if gen != self._generation:
                        break
                    proc.stdin.write(payload[offset : offset + WRITE_CHUNK_BYTES])
                    await proc.stdin.drain()
            if proc is not None and proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
            if proc is not None and gen == self._generation:
                await proc.wait()
            await prod_task
        except asyncio.CancelledError:
            metrics.interrupted = True
            raise
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
            metrics.error = f"{type(exc).__name__}: {exc}"
        finally:
            if not prod_task.done():
                prod_task.cancel()
            with suppress(asyncio.CancelledError, httpx.HTTPError, OSError, RuntimeError, ValueError):
                await prod_task
            if proc is not None:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    with suppress(OSError):
                        proc.stdin.close()
                if proc.returncode is None:
                    with suppress(ProcessLookupError, OSError):
                        proc.terminate()
                    with suppress(asyncio.TimeoutError, OSError):
                        await asyncio.wait_for(proc.wait(), timeout=0.5)
                if self._proc is proc:
                    self._proc = None
            metrics.total_ms = round((perf_counter() - started) * 1000)
            if gen == self._generation:
                self._speaking = False
                self._last_stopped_at = self._clock()

    async def wait(self) -> None:
        """Await completion of the currently active spoken utterance (useful for tests/CLI)."""
        task = self._task
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task

    async def close(self) -> None:
        """Stop playback and close the persistent HTTP client."""
        task = self._task
        self.cancel()
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
