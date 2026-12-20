"""Streaming local speech perception using Silero VAD and Parakeet.

Feeds audio chunks incrementally into Parakeet during speech so partial
transcripts arrive every ~320 ms, stop commands fire mid-utterance without
waiting for silence, and finalization only decodes the trailing tail.
"""

from __future__ import annotations

import asyncio
from array import array
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Literal, Protocol

from freefall.audio.utterance import is_stop
from tandem.intent import STOP, normalize_voice

CHUNK_BYTES = 1024  # 512 signed 16-bit samples = 32 ms at 16 kHz.
DEFAULT_PAUSE_FRAMES = 11  # 352 ms pause: preserves natural comma pauses without stalling.
DEFAULT_FEED_FRAMES = 15  # 480 ms cadence for lightweight mid-utterance stop checks.
MAX_UTTERANCE_BYTES = 20 * 32000


def pcm16_to_float(pcm: bytes) -> array[float]:
    """Convert 16-bit signed little-endian PCM bytes to normalized float32 samples."""
    return array("f", (sample / 32768.0 for sample in array("h", pcm)))


def is_stop_transcript(text: str) -> bool:
    """Return True if a transcript asks Tandem to stop listening or acting."""
    normalized = normalize_voice(text)
    return bool(normalized) and (normalized in STOP or is_stop(normalized))


@dataclass(frozen=True)
class SpeechEvent:
    """One incremental or completed speech observation."""

    kind: Literal["onset", "partial", "final", "empty", "stop"]
    text: str
    stt_ms: int
    utterance_id: int
    speech_end: float | None = None
    detected: float | None = None
    speech_start: float | None = None
    hearing_ms: int | None = None


class StreamingTranscriber(Protocol):
    """Minimal seam for incremental speech-to-text backends."""

    def feed(self, pcm: bytes) -> str:
        """Feed newly captured PCM16 audio and return the current full transcript."""
        ...

    def finalize(self, tail: bytes = b"") -> str:
        """Flush any remaining audio, return the final transcript, and reset."""
        ...

    def reset(self) -> None:
        """Discard in-flight utterance state without finalizing."""
        ...


class _StreamTextLike(Protocol):
    full: str


class _ParakeetStreamLike(Protocol):
    def feed(self, pcm: array[float]) -> object: ...
    def finalize(self) -> object: ...
    def reset(self) -> None: ...
    def text(self) -> _StreamTextLike: ...


class ParakeetStreamTranscriber:
    """Leases a fresh transcribe_cpp Parakeet buffered stream per utterance.

    In transcribe_cpp, `Stream.reset()` releases the session's stream lease
    permanently, so each utterance opens a new stream via `open_stream`.
    """

    def __init__(self, open_stream: Callable[[], _ParakeetStreamLike]) -> None:
        self._open_stream = open_stream
        self._stream: _ParakeetStreamLike | None = None

    def __enter__(self) -> ParakeetStreamTranscriber:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.reset()

    def _active(self) -> _ParakeetStreamLike:
        if self._stream is None:
            self._stream = self._open_stream()
        return self._stream

    def feed(self, pcm: bytes) -> str:
        stream = self._active()
        if pcm:
            stream.feed(pcm16_to_float(pcm))
        return str(stream.text().full).strip()

    def finalize(self, tail: bytes = b"") -> str:
        stream = self._stream
        if stream is None and not tail:
            return ""
        try:
            stream = self._active()
            if tail:
                stream.feed(pcm16_to_float(tail))
            stream.finalize()
            return str(stream.text().full).strip()
        finally:
            self.reset()

    def reset(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.reset()


class BatchTranscriberAdapter:
    """Adapts a plain batch `transcribe(pcm) -> str` callable to StreamingTranscriber.

    When `check_partials=True`, `feed()` runs the callable on the buffered prefix
    so mid-utterance `"Stop"` commands still trigger immediately while `finalize()`
    always runs full-context transcription for maximum accuracy.
    """

    def __init__(self, transcribe: Callable[[bytes], str], *, check_partials: bool = False) -> None:
        self._transcribe = transcribe
        self._check_partials = check_partials
        self._buf = bytearray()

    def feed(self, pcm: bytes) -> str:
        self._buf.extend(pcm)
        if not self._check_partials or not self._buf:
            return ""
        return self._transcribe(bytes(self._buf)).strip()

    def finalize(self, tail: bytes = b"") -> str:
        if tail:
            self._buf.extend(tail)
        pcm = bytes(self._buf)
        self._buf.clear()
        return self._transcribe(pcm).strip() if pcm else ""

    def reset(self) -> None:
        self._buf.clear()


async def speech_events(
    chunks: AsyncIterator[bytes],
    transcriber: StreamingTranscriber,
    *,
    voiced: Callable[[bytes], bool],
    status: Callable[[str], None] = lambda _: None,
    idle_status: str = "Listening",
    pause_frames: int = DEFAULT_PAUSE_FRAMES,
    feed_frames: int = DEFAULT_FEED_FRAMES,
    preprocess: Callable[[bytes], bytes] | None = None,
) -> AsyncIterator[SpeechEvent]:
    """Yield onset, live partial, final, and immediate stop events from raw PCM chunks."""
    lead: deque[bytes] = deque(maxlen=10)
    pending = bytearray()
    total_bytes = 0
    active = False
    consecutive = 0
    quiet = 0
    resume_voiced = 0
    utterance_id = 0
    last_partial = ""
    feed_bytes = max(CHUNK_BYTES, feed_frames * CHUNK_BYTES)

    speech_start = speech_end = None
    hearing_ms = None
    async for raw_chunk in chunks:
        chunk = preprocess(raw_chunk) if preprocess is not None else raw_chunk
        speaking = voiced(chunk)
        if not active:
            lead.append(chunk)
            consecutive = consecutive + 1 if speaking else 0
            if consecutive == 1:
                speech_start = perf_counter()
            if consecutive >= 2:
                speech_end = perf_counter()
                active = True
                utterance_id += 1
                last_partial = ""
                pending.clear()
                initial = b"".join(lead)
                lead.clear()
                pending.extend(initial)
                total_bytes = len(initial)
                consecutive = 0
                quiet = 0
                resume_voiced = 0
                status("Hearing speech")
                if speech_start is not None:
                    hearing_ms = round((perf_counter() - speech_start) * 1000)
                yield SpeechEvent("onset", "", 0, utterance_id, speech_start=speech_start)
            continue

        if total_bytes < MAX_UTTERANCE_BYTES:
            pending.extend(chunk)
            total_bytes += len(chunk)

        if speaking:
            if quiet == 0:
                resume_voiced = 0
            else:
                # Require two consecutive voiced frames to cancel an in-progress pause
                # so a single 32 ms desk click, breath, or fan gust does not stall speech-end.
                resume_voiced += 1
                if resume_voiced >= 2:
                    quiet = 0
                    resume_voiced = 0
                else:
                    quiet += 1
        else:
            resume_voiced = 0
            quiet += 1

        if speaking and quiet == 0:
            speech_end = perf_counter()

        if len(pending) >= feed_bytes and quiet < pause_frames:
            slice_bytes = bytes(pending)
            pending.clear()
            t0 = perf_counter()
            partial = await asyncio.to_thread(transcriber.feed, slice_bytes)
            stt_ms = round((perf_counter() - t0) * 1000)
            if partial and partial != last_partial:
                last_partial = partial
                if is_stop_transcript(partial):
                    await asyncio.to_thread(transcriber.reset)
                    active = False
                    pending.clear()
                    total_bytes = 0
                    yield SpeechEvent("stop", partial, stt_ms, utterance_id)
                    return
                yield SpeechEvent("partial", partial, stt_ms, utterance_id)

        if quiet >= pause_frames:
            tail = bytes(pending)
            pending.clear()
            active = False
            resume_voiced = 0
            overflowed = total_bytes >= MAX_UTTERANCE_BYTES
            total_bytes = 0
            if overflowed:
                await asyncio.to_thread(transcriber.reset)
                status("Request too long. Please repeat in a shorter phrase.")
                continue
            t0 = perf_counter()
            final_text = await asyncio.to_thread(transcriber.finalize, tail)
            stt_ms = round((perf_counter() - t0) * 1000)
            if is_stop_transcript(final_text):
                yield SpeechEvent("stop", final_text, stt_ms, utterance_id)
                return
            if final_text:
                yield SpeechEvent("final", final_text, stt_ms, utterance_id, speech_end, t0, hearing_ms=hearing_ms)
            else:
                # Clear the non-auto-resetting "Hearing speech" indicator on empty transcripts.
                status(idle_status)
                yield SpeechEvent("empty", "", stt_ms, utterance_id)
