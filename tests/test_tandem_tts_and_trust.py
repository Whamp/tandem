"""Tests for streamlined live trust mode, speakable preprocessing, and Kokoro TTS barge-in."""

from __future__ import annotations

import asyncio
import io
from argparse import Namespace
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from brain_host import as_brain_host
from PIL import Image

from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem import screen, voice
from tandem.audio_filter import AdaptiveVoiceGate
from tandem.continuous import ContinuousLoop
from tandem.intent import normalize_voice, tts_toggle_intent
from tandem.speakable import to_speakable_lines
from tandem.speech import SpeechEvent
from tandem.stream_planner import TurnMetrics
from tandem.tts import ECHO_TAIL_S, ECHO_TRANSCRIPT_WINDOW_S, KokoroSpeaker


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", "")


def make_snapshot(
    *,
    window_class: str = "chromium",
    title: str = "Docs",
    frame: Frame | None = None,
) -> screen.Snapshot:
    if frame is None:
        buf = io.BytesIO()
        Image.new("RGB", (320, 200), "white").save(buf, "JPEG")
        frame = Frame(buf.getvalue(), 320, 200, 1.0, seq=1)
    win = {
        "pid": 100,
        "address": "0xabc",
        "class": window_class,
        "title": title,
        "at": [0, 0],
        "size": [320, 200],
    }
    table, tokens = screen.controls(win, frame, [])
    return screen.Snapshot(window=win, frame=frame, table=table, tokens=tokens)


class FakePlanner:
    name = "fake-planner"
    supports_images = True

    def __init__(self, turns: list[list[str]]) -> None:
        self._turns = list(turns)
        self.has_thread = False
        self.last_metrics = TurnMetrics()

    async def warm(self) -> None:
        return None

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        self.has_thread = True
        lines = self._turns.pop(0) if self._turns else ['done "Done"']
        self.last_metrics = TurnMetrics(turn_ms=10)
        for line in lines:
            yield line

    async def interrupt(self) -> None:
        return None

    def reset(self) -> None:
        self.has_thread = False


class FakeWatcher:
    focus_since = 0

    def __init__(self, snapshots: list[screen.Snapshot]) -> None:
        self._snapshots = list(snapshots)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def set_active(self, active: bool) -> None:
        return None

    def poke(self) -> None:
        return None

    def latest(self) -> screen.Snapshot | None:
        return self._snapshots[-1] if self._snapshots else None

    def windows(self) -> list[dict[str, Any]]:
        snap = self.latest()
        return [snap.window] if snap else []

    async def refresh_now(self, *, refresh_windows: bool = False) -> screen.Snapshot | None:
        return self.latest()

    async def wait_for_change(self, before_seq: int, *, timeout_s: float = 0.45) -> screen.Snapshot | None:
        return self.latest()

    async def ready_for_text(self) -> bool:
        return True


class _FakeStdin:
    def __init__(self, on_write: asyncio.Event | None = None, hold: asyncio.Event | None = None) -> None:
        self.chunks: list[bytes] = []
        self._closing = False
        self._on_write = on_write
        self._hold = hold

    def is_closing(self) -> bool:
        return self._closing

    def write(self, data: bytes) -> None:
        if self._closing:
            raise BrokenPipeError("closed")
        self.chunks.append(bytes(data))
        if self._on_write is not None:
            self._on_write.set()

    async def drain(self) -> None:
        if self._hold is not None:
            await self._hold.wait()

    def close(self) -> None:
        self._closing = True


class _FakePlayerProc:
    def __init__(self, on_write: asyncio.Event | None = None, hold: asyncio.Event | None = None) -> None:
        self.stdin = _FakeStdin(on_write=on_write, hold=hold)
        self.returncode: int | None = None
        self.terminated = False
        self._done = asyncio.Event()

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15
        self.stdin.close()
        self._done.set()

    async def wait(self) -> int:
        if self.returncode is None and self.stdin.is_closing():
            self.returncode = 0
            self._done.set()
        await self._done.wait()
        return self.returncode if self.returncode is not None else 0


def test_speakable_converts_markdown_paths_shas_tables_and_units() -> None:
    raw = (
        "### Benchmark Summary\n\n"
        "| Provider | Cache | Time |\n"
        "| --- | --- | --- |\n"
        "| Go Fast | 79.0% | 3.36s |\n\n"
        "Updated `/home/will/projects/tandem/tandem/continuous.py` (commit 517d86c) "
        "with `--image-history all` on http://127.0.0.1:8880 at 14:30 PT on 2026-12-19.\n"
        "All 399/399 tests passed in 142ms."
    )
    lines = to_speakable_lines(raw)
    joined = " ".join(lines)
    assert lines[0] == "Benchmark Summary."
    assert "79.0 percent" in joined
    assert "3.36 seconds" in joined
    assert "continuous dot P Y" in joined
    assert "517d86c" not in joined
    assert "dash dash image history all" in joined
    assert "localhost on port eighty-eight eighty" in joined
    assert "2 30 PM Pacific" in joined
    assert "December 19, 2026" in joined
    assert "399 out of 399" in joined
    assert "142 milliseconds" in joined
    assert to_speakable_lines("   \n\t ") == []


def test_kokoro_speaker_pipelines_sentence_two_while_sentence_one_plays() -> None:
    async def run() -> None:
        first_written = asyncio.Event()
        release_playback = asyncio.Event()
        second_synthesized = asyncio.Event()
        synthesized: list[str] = []
        proc = _FakePlayerProc(on_write=first_written, hold=release_playback)

        async def fake_synth(line: str, voice_name: str, speed: float) -> bytes:
            assert voice_name == "af_sarah"
            assert speed == 1.08
            synthesized.append(line)
            if len(synthesized) == 2:
                second_synthesized.set()
            return b"\x01\x00" * 400

        async def fake_player() -> _FakePlayerProc:
            return proc

        speaker = KokoroSpeaker(synthesize=fake_synth, player_factory=fake_player)  # type: ignore[arg-type]
        speaker.speak("First sentence. Second sentence.")
        # Playback pauses inside drain() on sentence 1 while producer synthesizes sentence 2 concurrently.
        await asyncio.wait_for(first_written.wait(), timeout=2.0)
        await asyncio.wait_for(second_synthesized.wait(), timeout=2.0)
        assert synthesized == ["First sentence.", "Second sentence."]
        assert speaker.speaking is True

        release_playback.set()
        await asyncio.wait_for(speaker.wait(), timeout=2.0)
        assert speaker.speaking is False
        assert speaker.last_metrics.sentences == 2
        assert speaker.last_metrics.ttfa_ms is not None
        assert speaker.last_metrics.interrupted is False
        await speaker.close()

    asyncio.run(run())


def test_kokoro_speaker_cancel_cuts_playback_and_stops_remaining_sentences() -> None:
    async def run() -> None:
        first_written = asyncio.Event()
        hold_playback = asyncio.Event()
        synthesized: list[str] = []
        gate_third = asyncio.Event()
        proc = _FakePlayerProc(on_write=first_written, hold=hold_playback)

        async def fake_synth(line: str, _voice: str, _speed: float) -> bytes:
            synthesized.append(line)
            if len(synthesized) >= 3:
                await gate_third.wait()
            return b"\x02\x00" * 400

        async def fake_player() -> _FakePlayerProc:
            return proc

        now = [100.0]
        speaker = KokoroSpeaker(
            synthesize=fake_synth,
            player_factory=fake_player,  # type: ignore[arg-type]
            clock=lambda: now[0],
        )
        speaker.speak("One. Two. Three. Four. Five.")
        await asyncio.wait_for(first_written.wait(), timeout=2.0)
        assert speaker.speaking is True

        speaker.cancel()
        assert proc.terminated is True
        assert speaker.speaking is False
        assert speaker.in_echo_window is True
        assert speaker.last_metrics.interrupted is True
        await asyncio.wait_for(speaker.wait(), timeout=2.0)
        assert "Five." not in synthesized

        now[0] += ECHO_TAIL_S + 0.05
        assert speaker.in_echo_window is False
        await speaker.close()

    asyncio.run(run())


def test_kokoro_speaker_echo_guard_filters_self_echo_never_stop_or_wake() -> None:
    async def run() -> None:
        now = [50.0]

        async def fake_synth(_line: str, _voice: str, _speed: float) -> bytes:
            return b"\x01\x00" * 100

        async def fake_player() -> _FakePlayerProc:
            return _FakePlayerProc()

        speaker = KokoroSpeaker(
            synthesize=fake_synth,
            player_factory=fake_player,  # type: ignore[arg-type]
            clock=lambda: now[0],
        )
        speaker.speak("You have 3 threads running in Tandem.")
        await asyncio.wait_for(speaker.wait(), timeout=2.0)

        # Right after speaking: probable echo of our own reply is filtered.
        assert speaker.is_probable_echo("three threads running in Tandem") is True
        assert speaker.is_probable_echo("You have 3 threads running") is True
        # Distinct human commands, stop, and wake phrase are never filtered.
        assert speaker.is_probable_echo("Open Calculator") is False
        assert speaker.is_probable_echo("Stop listening") is False
        assert speaker.is_probable_echo("Hey Tandem, threads running in Tandem") is False
        # After echo window expires, nothing is filtered.
        now[0] += ECHO_TRANSCRIPT_WINDOW_S + 0.1
        assert speaker.is_probable_echo("You have 3 threads running in Tandem") is False
        await speaker.close()

    asyncio.run(run())


def test_adaptive_voice_gate_rms_boost_blocks_quiet_echo_but_allows_louder_barge_in() -> None:
    gate = AdaptiveVoiceGate(noise_floor=0.01)
    # Normal sensitivity (rms_boost=1.0): 0.02 RMS (2x floor) triggers onset.
    assert gate.evaluate(0.80, 0.02, active=False, rms_boost=1.0) is True
    # Echo-aware sensitivity (rms_boost=2.2): 0.02 RMS does NOT trip VAD, 0.04 RMS DOES trip barge-in.
    assert gate.evaluate(0.80, 0.02, active=False, rms_boost=2.2) is False
    assert gate.evaluate(0.80, 0.04, active=False, rms_boost=2.2) is True


def test_continuous_loop_direct_mode_skips_confirmations_and_speaks_with_barge_in() -> None:
    async def run() -> None:
        planner = FakePlanner(
            [
                ["press ctrl+w", 'done "Closed the tab."'],
            ]
        )
        snap = make_snapshot(window_class="chromium", title="Docs")
        watcher = FakeWatcher([snap])
        spoken: list[str] = []
        barged: list[str] = []
        ask = AsyncMock(return_value=False)

        loop = ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=lambda _msg: None,
            speak=spoken.append,
            on_barge_in=lambda: barged.append("cut"),
            watcher=watcher,
            confirm=ask,
            confirmations=False,
        )
        with patch("tandem.continuous.execute_input", new=AsyncMock()) as exec_mock:
            await loop.submit_speech("Hey Tandem, close this tab", wait=True)

        assert exec_mock.await_count == 1
        assert ask.await_count == 0
        assert spoken == ["Closed the tab."]

        await loop.on_speech_onset()
        assert barged == ["cut"]

    asyncio.run(run())


def test_continuous_loop_does_not_repeat_say_on_generic_done() -> None:
    async def run() -> None:
        planner = FakePlanner([['say "You have 3 threads running."', 'done "Done"']])
        watcher = FakeWatcher([make_snapshot()])
        spoken: list[str] = []
        loop = ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=lambda _msg: None,
            speak=spoken.append,
            watcher=watcher,
            confirmations=False,
        )
        await loop.submit_speech("Hey Tandem, check threads", wait=True)
        assert spoken == ["You have 3 threads running."]

    asyncio.run(run())


def test_run_voice_live_defaults_to_direct_drive_no_confirmations_and_speaker(monkeypatch) -> None:
    captured: list[voice.VoiceSession] = []

    async def capture_session(session: voice.VoiceSession, wav) -> None:
        captured.append(session)

    monkeypatch.setattr(voice.DecisionService, "start", AsyncMock())
    monkeypatch.setattr(voice.DurablePlanner, "warm", AsyncMock())
    monkeypatch.setattr(voice, "listen_with_parakeet", capture_session)
    monkeypatch.setattr(voice, "has_pipewire_aec", lambda: False)
    monkeypatch.setattr(KokoroSpeaker, "warm", AsyncMock(return_value=True))
    ask_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(voice, "ask_user", ask_mock)

    # 1. Default --live: direct Drive, confirmations off, Kokoro attached (off until toggled by voice or --speak), zero consent dialog!
    args = Namespace(planner="fireworks", legacy_loop=False, live=True, notify=False, wav=None)
    asyncio.run(voice.run_voice(args))
    s = captured[-1]
    assert s.live is True
    assert s.drive is True
    assert s.confirmations is False
    assert isinstance(s.speaker, KokoroSpeaker)
    assert s.speak_enabled is False
    assert ask_mock.await_count == 0

    # 2. Opt-in --speak starts with spoken replies enabled.
    args_speak = Namespace(planner="fireworks", legacy_loop=False, live=True, notify=False, wav=None, speak=True)
    asyncio.run(voice.run_voice(args_speak))
    assert captured[-1].speak_enabled is True

    # 3. Opt-in --confirm + --background + --no-speak
    args2 = Namespace(
        planner="fireworks",
        legacy_loop=False,
        live=True,
        notify=False,
        wav=None,
        confirm=True,
        background=True,
        speak=False,
    )
    asyncio.run(voice.run_voice(args2))
    s2 = captured[-1]
    assert s2.drive is False
    assert s2.confirmations is True
    assert s2.speaker is None
    assert s2.speak_enabled is False


def test_tts_toggle_intent_matches_natural_voice_commands_and_ignores_other_requests() -> None:
    for phrase in (
        "Turn off text to speech",
        "Hey Tandem, turn text to speech off",
        "TTS off",
        "T T S off",
        "Mute voice",
        "Stop talking",
        "Quiet mode",
    ):
        assert tts_toggle_intent(normalize_voice(phrase)) is False, phrase

    for phrase in (
        "Turn on text to speech",
        "Hey Tandem, turn text to speech on",
        "TTS on",
        "Unmute voice",
        "Speak replies",
        "Read replies aloud",
    ):
        assert tts_toggle_intent(normalize_voice(phrase)) is True, phrase

    for phrase in (
        "Ask T3 to turn off TTS in the config",
        "Open Calculator",
        "Stop listening",
        "What is on my calendar?",
    ):
        assert tts_toggle_intent(normalize_voice(phrase)) is None, phrase


def test_listen_continuous_toggles_tts_by_voice_without_calling_planner() -> None:
    async def run() -> None:
        planner = FakePlanner([['done "Done"']])
        speaker = MagicMock(spec=KokoroSpeaker)
        speaker.is_probable_echo.return_value = False
        speaker.warm = AsyncMock(return_value=True)
        speaker.speak = MagicMock()
        speaker.cancel = MagicMock()
        statuses: list[str] = []

        session = voice.VoiceSession(
            live=True,
            planner="fireworks",
            terra=None,
            status=statuses.append,
            loop_planner=planner,
            speaker=speaker,
            speak_enabled=False,
            confirmations=False,
        )
        session.drive = True

        async def fake_events(*_args, **_kwargs) -> AsyncIterator[SpeechEvent]:
            yield SpeechEvent(kind="final", text="Hey Tandem, turn on text to speech", stt_ms=40, utterance_id=1)
            yield SpeechEvent(kind="final", text="Turn off text to speech", stt_ms=40, utterance_id=2)
            yield SpeechEvent(kind="stop", text="stop listening", stt_ms=30, utterance_id=3)

        async def empty_chunks() -> AsyncIterator[bytes]:
            if False:
                yield b""

        with (
            patch("tandem.voice.speech_events", fake_events),
            patch.object(ContinuousLoop, "start", new=AsyncMock()),
            patch.object(ContinuousLoop, "stop_all", new=AsyncMock()),
            patch.object(ContinuousLoop, "submit_speech", new=AsyncMock()) as submit_mock,
        ):
            await session.listen_continuous(empty_chunks(), MagicMock(), voiced=lambda _: False, replay=False)

        assert submit_mock.await_count == 0
        assert speaker.warm.await_count == 1
        speaker.speak.assert_called_once_with("Spoken replies on.")
        assert speaker.cancel.call_count >= 1
        assert session.speak_enabled is False
        assert "Spoken replies on" in statuses
        assert "Spoken replies off" in statuses

    asyncio.run(run())


def test_listen_continuous_filters_echo_and_cancels_speaker_on_stop() -> None:
    async def run() -> None:
        planner = FakePlanner([['done "Done"']])
        speaker = MagicMock(spec=KokoroSpeaker)
        speaker.is_probable_echo.side_effect = lambda txt: "three threads" in txt.lower()
        speaker.speak = MagicMock()
        speaker.cancel = MagicMock()

        session = voice.VoiceSession(
            live=True,
            planner="fireworks",
            terra=None,
            status=lambda _m: None,
            loop_planner=planner,
            speaker=speaker,
            confirmations=False,
        )
        session.drive = True

        async def fake_events(*_args, **_kwargs) -> AsyncIterator[SpeechEvent]:
            yield SpeechEvent(kind="onset", text="", stt_ms=0, utterance_id=1)
            yield SpeechEvent(kind="final", text="three threads running in Tandem", stt_ms=50, utterance_id=1)
            yield SpeechEvent(kind="stop", text="stop listening", stt_ms=40, utterance_id=2)

        async def empty_chunks() -> AsyncIterator[bytes]:
            if False:
                yield b""

        with (
            patch("tandem.voice.speech_events", fake_events),
            patch.object(ContinuousLoop, "start", new=AsyncMock()),
            patch.object(ContinuousLoop, "stop_all", new=AsyncMock()),
            patch.object(ContinuousLoop, "submit_speech", new=AsyncMock()) as submit_mock,
        ):
            await session.listen_continuous(empty_chunks(), MagicMock(), voiced=lambda _: False, replay=False)

        assert submit_mock.await_count == 0  # self-echo transcript was dropped
        assert speaker.cancel.call_count >= 2  # onset barge-in + stop
        assert session.stop.stopped is True

    asyncio.run(run())


def test_continuous_loop_direct_mode_respects_killswitch_even_with_confirmations_off() -> None:
    async def run() -> None:
        planner = FakePlanner([["press ctrl+w", 'done "Closed"']])
        watcher = FakeWatcher([make_snapshot(frame=Frame(b"x", 100, 100, 1.0))])
        stop = KillSwitch()
        stop.trigger("voice stop")
        loop = ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=stop,
            status=lambda _m: None,
            watcher=watcher,
            confirmations=False,
        )
        with patch("tandem.continuous.execute_input", new=AsyncMock()) as exec_mock:
            await loop.submit_speech("Hey Tandem, close this tab", wait=True)
        assert exec_mock.await_count == 0

    asyncio.run(run())
