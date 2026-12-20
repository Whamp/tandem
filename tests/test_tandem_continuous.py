"""Offline tests for the continuous perception, streaming speech, and cached planner loop."""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from brain_host import as_brain_host
from PIL import Image

from freefall.providers import chatgpt
from freefall.providers.base import ProviderError
from freefall.providers.fake import FakeProvider
from freefall.safety.killswitch import KillSwitch
from freefall.server.session import Session
from freefall.config import Config
from freefall.types import Frame
from tandem import audio_filter, continuous, perception, pi_planner, screen, speech, stream_planner, voice
from tandem.decisions import DecisionService
from tandem.t3 import T3Code

WINDOW = {
    "pid": 42,
    "address": "0x12",
    "title": "Google Calendar - Day",
    "at": [100, 100],
    "size": [1024, 640],
    "class": "calendar",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", "")
    apps = tmp_path / ".local/share/applications"
    apps.mkdir(parents=True, exist_ok=True)
    (apps / "Google Calendar.desktop").write_text("[Desktop Entry]\nStartupWMClass=calendar\n")
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError("Unexpected subprocess"))
    )


def make_jpeg(color: str = "white", size: tuple[int, int] = (320, 200)) -> tuple[bytes, tuple[int, int]]:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue(), size


def make_button(label: str, *, x: int = 140, password: bool = False, focused: bool = False) -> dict[str, Any]:
    return {
        "role": "button",
        "label": label,
        "element_token": f"tok:{label}",
        "actions": ["press"],
        "frame": {"x": x, "y": 120, "w": 100, "h": 36},
        "is_password": password,
        "focused": focused,
    }


class FakeCodexTransport(chatgpt.Transport):
    """In-memory JSON-RPC transport mimicking codex app-server for PersistentTerraSession tests."""

    def __init__(self, turn_scripts: list[list[dict[str, Any]]]) -> None:
        self.turn_scripts = list(turn_scripts)
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._thread_seq = 0
        self._turn_seq = 0

    async def start(self) -> None:
        return None

    async def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)
        method = msg.get("method")
        rid = msg.get("id")
        if method == "initialize":
            await self._incoming.put({"id": rid, "result": {"serverInfo": {"name": "fake-codex"}}})
        elif method == "account/read":
            await self._incoming.put({"id": rid, "result": {"account": {"type": "chatgpt"}}})
        elif method == "mcpServerStatus/list":
            await self._incoming.put({"id": rid, "result": {"data": []}})
        elif method == "thread/start":
            self._thread_seq += 1
            await self._incoming.put({"id": rid, "result": {"thread": {"id": f"thr_{self._thread_seq}"}}})
        elif method == "turn/start":
            self._turn_seq += 1
            tid = msg["params"]["threadId"]
            turn_id = f"turn_{self._turn_seq}"
            await self._incoming.put({"id": rid, "result": {"turn": {"id": turn_id}}})
            script = self.turn_scripts.pop(0) if self.turn_scripts else []
            for event in script:
                patched = dict(event)
                params = dict(patched.get("params") or {})
                params.setdefault("threadId", tid)
                patched["params"] = params
                await self._incoming.put(patched)
        elif method == "turn/interrupt":
            await self._incoming.put({"id": rid, "result": {}})

    async def recv(self) -> dict[str, Any] | None:
        return await self._incoming.get()

    async def close(self) -> None:
        await self._incoming.put(None)


class ScriptedLoopPlanner:
    """Offline LoopPlanner that records every turn's prompt/frame and yields scripted lines."""

    name = "scripted-terra"
    supports_images = True

    def __init__(self, turns: list[list[str]], *, delay_s: float = 0.0) -> None:
        self.turns = list(turns)
        self.delay_s = delay_s
        self.calls: list[dict[str, Any]] = []
        self.interrupted = 0
        self._last_jpeg: bytes | None = None
        self._turn_count = 0
        self.last_metrics = stream_planner.TurnMetrics()

    @property
    def has_thread(self) -> bool:
        return self._turn_count > 0

    async def warm(self) -> None:
        return None

    async def interrupt(self) -> None:
        self.interrupted += 1

    def reset(self) -> None:
        self._turn_count = 0
        self._last_jpeg = None

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        sent_image = bool(
            frame is not None and frame.jpeg and not frame.meta.get("password") and frame.jpeg != self._last_jpeg
        )
        if sent_image and frame is not None:
            self._last_jpeg = frame.jpeg
        self.calls.append(
            {
                "text": text,
                "system_prompt": system_prompt,
                "frame": frame,
                "extra_frames": extra_frames,
                "sent_image": sent_image,
            }
        )
        lines = self.turns.pop(0) if self.turns else ["noop"]
        self._turn_count += 1
        self.last_metrics = stream_planner.TurnMetrics(
            first_token_ms=10,
            first_line_ms=15,
            turn_ms=20,
            cached_tokens=9000 if self._turn_count > 1 else 0,
            input_tokens=9700,
            sent_image=sent_image,
            thread_turns=self._turn_count,
        )
        for line in lines:
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            yield line


# ---------------------------------------------------------------------------
# 1. ScreenWatcher (tandem/perception.py)
# ---------------------------------------------------------------------------


def test_screen_watcher_deduplicates_frames_and_does_not_block_on_slow_cua() -> None:
    async def run() -> None:
        session = Session(Config(decider="local"))
        ax_gate = asyncio.Event()
        frames = [make_jpeg("white"), make_jpeg("white"), make_jpeg("blue")]
        idx = 0

        async def fake_shot(win: dict[str, Any], **kwargs: Any) -> tuple[bytes, tuple[int, int]]:
            nonlocal idx
            res = frames[min(idx, len(frames) - 1)]
            idx += 1
            return res

        async def slow_ax(win: dict[str, Any]) -> list[dict[str, Any]]:
            await ax_gate.wait()
            return [make_button("Week")]

        watcher = perception.ScreenWatcher(session, active_interval_s=0.05, idle_interval_s=0.05)
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", fake_shot),
            patch.object(screen, "accessible", slow_ax),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
        ):
            await watcher.start()
            try:
                # First capture returns immediately even while slow_ax is still blocked!
                snap1 = await asyncio.wait_for(watcher.refresh_now(), timeout=0.5)
                assert snap1.frame.seq == 1
                assert len(snap1.table.elements) == 0

                # Identical pixels do not push a duplicate frame.
                snap2 = await watcher.refresh_now()
                assert snap2.frame.seq == 1

                # Changed pixels push a new frame and wake wait_for_change.
                snap3 = await watcher.wait_for_change(1, timeout_s=0.5)
                assert snap3 is not None and snap3.frame.seq == 2

                # Unblocking slow_ax updates the table asynchronously.
                ax_gate.set()
                for _ in range(20):
                    latest = watcher.latest()
                    if latest is not None and len(latest.table.elements) == 1:
                        break
                    await asyncio.sleep(0.02)
                latest = watcher.latest()
                assert latest is not None and len(latest.table.elements) == 1
            finally:
                await watcher.stop()

    asyncio.run(run())


def test_screen_watcher_marks_password_field_focused() -> None:
    async def run() -> None:
        session = Session(Config(decider="local"))
        watcher = perception.ScreenWatcher(session, active_interval_s=0.05, idle_interval_s=0.05)
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(
                screen,
                "accessible",
                AsyncMock(return_value=[make_button("Password", password=True, focused=True)]),
            ),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
        ):
            await watcher.start()
            try:
                await watcher.refresh_now()
                for _ in range(20):
                    latest = watcher.latest()
                    if latest is not None and latest.frame.meta.get("password"):
                        break
                    await asyncio.sleep(0.02)
                latest = watcher.latest()
                assert latest is not None and latest.frame.meta.get("password") is True
                assert len(latest.table.elements) == 0
            finally:
                await watcher.stop()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 2. Streaming Speech (tandem/speech.py)
# ---------------------------------------------------------------------------


def test_speech_events_emits_partials_and_stops_mid_utterance() -> None:
    voiced_chunk = b"\x00\x20" * (speech.CHUNK_BYTES // 2)
    silent_chunk = bytes(speech.CHUNK_BYTES)

    class FakeStreamTranscriber:
        def __init__(self, partials: list[str], final: str) -> None:
            self.partials = list(partials)
            self.final = final
            self.finalized = 0
            self.reset_calls = 0

        def feed(self, pcm: bytes) -> str:
            return self.partials.pop(0) if self.partials else ""

        def finalize(self, tail: bytes = b"") -> str:
            self.finalized += 1
            return self.final

        def reset(self) -> None:
            self.reset_calls += 1

    async def audio_stop() -> AsyncIterator[bytes]:
        # Continuous speech (no pause at all!) — stop must fire on partial!
        for _ in range(30):
            yield voiced_chunk

    async def run_stop() -> None:
        tx = FakeStreamTranscriber(["Stop", "Stop listening"], "never")
        events = [
            e async for e in speech.speech_events(audio_stop(), tx, voiced=lambda c: c == voiced_chunk, feed_frames=3)
        ]
        assert [e.kind for e in events] == ["onset", "stop"]
        assert events[-1].text == "Stop"
        assert tx.finalized == 0 and tx.reset_calls == 1

    asyncio.run(run_stop())

    async def audio_normal() -> AsyncIterator[bytes]:
        for _ in range(10):
            yield voiced_chunk
        for _ in range(speech.DEFAULT_PAUSE_FRAMES):
            yield silent_chunk

    async def run_normal() -> None:
        tx = FakeStreamTranscriber(["Show me", "Show me my week"], "Show me my week.")
        events = [
            e async for e in speech.speech_events(audio_normal(), tx, voiced=lambda c: c == voiced_chunk, feed_frames=3)
        ]
        assert [e.kind for e in events] == ["onset", "partial", "partial", "final"]
        assert events[-1].text == "Show me my week."
        assert tx.finalized == 1

    asyncio.run(run_normal())


# ---------------------------------------------------------------------------
# 3. PersistentTerraSession (tandem/stream_planner.py)
# ---------------------------------------------------------------------------


def test_persistent_terra_reuses_thread_streams_lines_and_elides_unchanged_image() -> None:
    async def run() -> None:
        scripts = [
            [
                {"method": "item/agentMessage/delta", "params": {"delta": "press w\nclick "}},
                {"method": "item/agentMessage/delta", "params": {"delta": "400 200\n"}},
                {
                    "method": "thread/tokenUsage/updated",
                    "params": {
                        "tokenUsage": {"last": {"cachedInputTokens": 0, "inputTokens": 9600, "outputTokens": 12}}
                    },
                },
                {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
            ],
            [
                {"method": "item/agentMessage/delta", "params": {"delta": 'done "Next week"'}},
                {
                    "method": "thread/tokenUsage/updated",
                    "params": {
                        "tokenUsage": {"last": {"cachedInputTokens": 9600, "inputTokens": 9650, "outputTokens": 6}}
                    },
                },
                {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
            ],
        ]
        transport = FakeCodexTransport(scripts)
        terra = stream_planner.PersistentTerraSession(
            argv=["fake-codex", "app-server"],
            transport_factory=lambda _argv, _cwd: transport,
            effort="low",
            service_tier="fast",
        )
        jpg, (w, h) = make_jpeg("white")
        frame = Frame(jpg, w, h, 1.0)
        try:
            lines1 = [line async for line in terra.stream_turn("Show week", system_prompt="SYS", frame=frame)]
            assert lines1 == ["press w", "click 400 200"]
            assert terra.last_metrics.sent_image is True
            assert terra.last_metrics.input_tokens == 9600

            # Same frame on turn 2 -> text-only delta, SAME thread_id, 9600 cached tokens!
            lines2 = [line async for line in terra.stream_turn("Next week", system_prompt="SYS", frame=frame)]
            assert lines2 == ['done "Next week"']
            assert terra.last_metrics.sent_image is False
            assert terra.last_metrics.cached_tokens == 9600

            thread_starts = [m for m in transport.sent if m.get("method") == "thread/start"]
            turn_starts = [m for m in transport.sent if m.get("method") == "turn/start"]
            assert len(thread_starts) == 1
            assert thread_starts[0]["params"]["dynamicTools"] == []
            assert thread_starts[0]["params"]["serviceTier"] == "fast"
            assert len(turn_starts) == 2
            assert len(turn_starts[0]["params"]["input"]) == 2  # image + text
            assert len(turn_starts[1]["params"]["input"]) == 1  # text only!
        finally:
            await chatgpt.close_all()

    asyncio.run(run())


def test_persistent_terra_fails_closed_on_unexpected_tool_and_never_sends_password_image() -> None:
    async def run() -> None:
        scripts = [
            [
                {"method": "item/started", "params": {"item": {"type": "commandExecution"}}},
            ]
        ]
        transport = FakeCodexTransport(scripts)
        terra = stream_planner.PersistentTerraSession(
            argv=["fake-codex-2", "app-server"],
            transport_factory=lambda _argv, _cwd: transport,
        )
        jpg, (w, h) = make_jpeg("white")
        secret_frame = Frame(jpg, w, h, 1.0, meta={"password": True})
        try:
            with pytest.raises(ProviderError, match="does not allow"):
                _ = [line async for line in terra.stream_turn("hi", system_prompt="SYS", frame=secret_frame)]
            turn_starts = [m for m in transport.sent if m.get("method") == "turn/start"]
            assert len(turn_starts[0]["params"]["input"]) == 1  # password frame omitted!
            assert not terra.has_thread  # reset after error
        finally:
            await chatgpt.close_all()

    asyncio.run(run())


def test_persistent_terra_rotates_thread_at_turn_limit() -> None:
    async def run() -> None:
        def ok_turn(text: str) -> list[dict[str, Any]]:
            return [
                {"method": "item/agentMessage/delta", "params": {"delta": text}},
                {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
            ]

        transport = FakeCodexTransport([ok_turn("noop"), ok_turn("noop"), ok_turn("noop")])
        terra = stream_planner.PersistentTerraSession(
            argv=["fake-codex-3", "app-server"],
            transport_factory=lambda _argv, _cwd: transport,
            max_thread_turns=2,
        )
        jpg, (w, h) = make_jpeg("white")
        frame = Frame(jpg, w, h, 1.0)
        try:
            for _ in range(3):
                _ = [line async for line in terra.stream_turn("tick", system_prompt="SYS", frame=frame)]
            assert terra.last_metrics.thread_rotated is True
            assert terra.last_metrics.sent_image is True  # re-sent image on rotated thread
            thread_starts = [m for m in transport.sent if m.get("method") == "thread/start"]
            assert len(thread_starts) == 2
        finally:
            await chatgpt.close_all()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 4. ContinuousLoop (tandem/continuous.py)
# ---------------------------------------------------------------------------


def test_terra_counts_consumed_turn_and_interrupts_only_once_on_early_close() -> None:
    async def run() -> None:
        transport = FakeCodexTransport(
            [
                [
                    {"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {"last": {"inputTokens": 37}}}},
                    {"method": "item/agentMessage/delta", "params": {"delta": "press esc\npress right\n"}},
                ]
            ]
        )
        planner = stream_planner.PersistentTerraSession(
            argv=["early-close", "app-server"], transport_factory=lambda *_: transport, max_thread_turns=1
        )
        try:
            stream = planner.stream_turn("Dismiss", system_prompt="SYS")
            assert await anext(stream) == "press esc"
            await planner.interrupt()
            await stream.aclose()
            await asyncio.sleep(0)
            assert planner.last_metrics.thread_turns == 1 and not planner.has_thread
            assert planner.last_metrics.input_tokens == 37
            assert sum(m.get("method") == "turn/interrupt" for m in transport.sent) == 1
        finally:
            await chatgpt.close_all()

    asyncio.run(run())


@pytest.mark.parametrize("timeout", [False, True])
def test_text_planner_does_not_transcribe_a_new_window_before_accessibility_returns(timeout: bool) -> None:
    from tandem import desktop_text

    async def run() -> None:
        planner = ScriptedLoopPlanner([["noop"]])
        planner.supports_images = False
        loop = continuous.ContinuousLoop(planner=planner, names={}, live=False, drive=False, stop=KillSwitch())

        async def delayed_check(window):
            if timeout:
                await asyncio.Event().wait()
            await asyncio.sleep(0.06)
            return [make_button("Password", password=True, focused=True)]

        with (
            patch.object(screen, "active_window", return_value=WINDOW),
            patch.object(screen, "screenshot", return_value=make_jpeg()),
            patch.object(screen, "accessible", side_effect=delayed_check),
            patch.object(perception, "command", return_value="[]"),
            patch.object(desktop_text, "menu_layer", return_value=None),
            patch.object(desktop_text, "which", return_value="tesseract"),
            patch.object(desktop_text, "window_text", return_value="must not leave") as read,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Hey Tandem, what is this?", wait=True)
                assert "must not leave" not in planner.calls[0]["text"]
                read.assert_not_awaited()
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_new_controls_on_the_same_frame_replace_the_planner_snapshot() -> None:
    planner = ScriptedLoopPlanner([])
    loop = continuous.ContinuousLoop(planner=planner, names={}, live=False, drive=False, stop=KillSwitch())
    frame = Frame(b"", 320, 200, 0.0)

    def view(label: str) -> screen.Snapshot:
        table, tokens = screen.controls(WINDOW, frame, [make_button(label)])
        return screen.Snapshot(WINDOW, frame, table, tokens)

    def prompt(snapshot: screen.Snapshot) -> str:
        return loop._format_tick_prompt(speech=None, interrupted=False, view=snapshot, receipts=[], tick=2)

    first, updated = view("First"), view("Changed")
    initial = prompt(first)
    assert "Controls FULL" in initial and "First" in initial
    planner._turn_count = 1
    assert "Controls UNCHANGED" in prompt(first)
    loop.session.elements.put(updated.table)
    assert loop.planner_controls is first.table
    assert "Changed" in prompt(updated)
    assert loop.planner_controls is updated.table


@pytest.mark.parametrize("stage", ["accessibility", "ocr"])
def test_stop_during_screen_read_prevents_a_provider_call(stage: str) -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner([["noop"]])
        planner.supports_images = False
        stop = KillSwitch()
        loop = continuous.ContinuousLoop(planner=planner, names={}, live=False, drive=False, stop=stop)

        async def ready():
            if stage == "accessibility":
                stop.trigger("stop during accessibility check")
            return True

        async def read(*args, **kwargs):
            stop.trigger("stop while reading")
            return "discard"

        with (
            patch.object(screen, "active_window", return_value=WINDOW),
            patch.object(screen, "screenshot", return_value=make_jpeg()),
            patch.object(screen, "accessible", return_value=[]),
            patch.object(perception, "command", return_value="[]"),
            patch.object(loop.watcher, "ready_for_text", side_effect=ready),
            patch.object(continuous, "desktop_text", side_effect=read) as observe,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Hey Tandem, read my screen.", wait=True)
                assert observe.await_count == int(stage == "ocr")
                assert not planner.calls
            finally:
                await loop.stop_all()

    asyncio.run(run())


@pytest.mark.parametrize("shortcut", ["hotkey control+l", "ctrl+l", "press not_a_key"])
def test_changed_focus_or_invalid_command_discards_the_rest_of_the_reply(shortcut: str) -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner([[shortcut, 'write "stale"'], ['done "Ready"']])
        loop = continuous.ContinuousLoop(
            planner=planner, names={}, live=True, drive=True, stop=KillSwitch(), confirm=AsyncMock(return_value=True)
        )
        with (
            patch.object(screen, "active_window", return_value=WINDOW),
            patch.object(screen, "screenshot", return_value=make_jpeg()),
            patch.object(screen, "accessible", return_value=[]),
            patch.object(perception, "command", return_value="[]"),
            patch.object(continuous, "execute_input") as posted,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Hey Tandem, focus the location bar.", wait=True)
                expected = [shortcut] if shortcut == "hotkey control+l" else []
                assert [c.args[0].raw for c in posted.await_args_list] == expected
                assert len(planner.calls) == 2
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_multi_tick_and_warm_followup_skips_jev() -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner(
            [
                ["press w"],
                ['done "Showing week of Dec 14-20"', "press left"],
                ["press right"],
                ['done "Showing week of Dec 21-27"'],
            ]
        )
        service = AsyncMock(spec=DecisionService)
        statuses: list[str] = []
        traces: list[dict[str, Any]] = []

        frames = [make_jpeg("white"), make_jpeg("blue"), make_jpeg("green")]
        frame_idx = 0

        async def fake_shot(win: dict[str, Any], **kwargs: Any) -> tuple[bytes, tuple[int, int]]:
            return frames[frame_idx]

        async def fake_exec(cmd: Any, *args: Any, **kwargs: Any) -> None:
            nonlocal frame_idx
            frame_idx = min(frame_idx + 1, len(frames) - 1)

        loop = continuous.ContinuousLoop(
            planner=planner,
            names={"calendar": "Google Calendar"},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=statuses.append,
            service=service,
            on_trace=lambda _vid, rec: traces.append(rec),
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", fake_shot),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", side_effect=fake_exec) as posted,
        ):
            await loop.start()
            try:
                # Wake phrase bypasses Jev even when cold!
                await loop.submit_speech("Hey Tandem, show me my week", stt_ms=40, wait=True)
                assert service.request.await_count == 0
                assert posted.await_count == 1
                assert traces[-1]["outcome"] == "done"
                assert "Dec 14-20" in statuses[-1]
                assert traces[-1]["usage"]["total"]["input_tokens"] == 19400
                assert traces[-1]["usage"]["planner"]["calls"] == 2

                # Warm follow-up also bypasses Jev AND skips resending unchanged screenshot!
                await loop.submit_speech("What about next week?", stt_ms=35, wait=True)
                assert service.request.await_count == 0
                assert posted.await_count == 2
                assert planner.calls[2]["sent_image"] is False
                assert traces[-1]["outcome"] == "done"
                assert "Dec 21-27" in statuses[-1]
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_adapts_visually_after_control_error() -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner(
            [
                ["press #1"],
                ["click 200 138"],
                ['done "Switched to Week view"'],
            ]
        )
        frames = [make_jpeg("white"), make_jpeg("blue")]
        frame_idx = 0

        async def fake_exec(cmd: Any, *args: Any, **kwargs: Any) -> None:
            nonlocal frame_idx
            if cmd.verb == "el_press":
                raise RuntimeError("Cua refused the control")
            frame_idx = 1

        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            require_addressed_when_cold=False,
        )
        traces: list[dict[str, Any]] = []
        loop.on_trace = lambda _vid, rec: traces.append(rec)

        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", side_effect=lambda *a, **k: frames[frame_idx]),
            patch.object(screen, "accessible", AsyncMock(return_value=[make_button("Week")])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", side_effect=fake_exec) as posted,
        ):
            await loop.start()
            try:
                await loop.watcher.refresh_now()
                # Wait for async accessibility table to attach.
                for _ in range(20):
                    latest = loop.watcher.latest()
                    if latest is not None and latest.table.elements:
                        break
                    await asyncio.sleep(0.02)
                await loop.submit_speech("Show me my week", wait=True)
                assert posted.await_count == 2
                assert "Cua refused the control" in planner.calls[1]["text"]
                assert traces[-1]["outcome"] == "done"
            finally:
                await loop.stop_all()

    asyncio.run(run())


@pytest.mark.parametrize("approved", [True, False])
def test_continuous_loop_enforces_real_freefall_confirmation(approved: bool) -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner([["press #1"], ['done "Deleted"']])
        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            on_trace=lambda _vid, rec: traces.append(rec),
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[make_button("Delete")])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "ask_user", AsyncMock(return_value=approved)) as ask,
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
        ):
            await loop.start()
            try:
                await loop.watcher.refresh_now()
                for _ in range(20):
                    latest = loop.watcher.latest()
                    if latest is not None and latest.table.elements:
                        break
                    await asyncio.sleep(0.02)
                await loop.submit_speech("Delete that", wait=True)
                ask.assert_awaited_once()
                assert posted.await_count == int(approved)
                assert traces[-1]["outcome"] == ("done" if approved else "denied")
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_dry_run_posts_nothing() -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner([["click 200 100", 'done "Clicked"']])
        statuses: list[str] = []
        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=False,
            drive=False,
            stop=KillSwitch(),
            status=statuses.append,
            on_trace=lambda _vid, rec: traces.append(rec),
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Click the button", wait=True)
                posted.assert_not_awaited()
                assert traces[-1]["outcome"] == "dry-run"
                assert traces[-1]["steps"][0]["posted"] is False
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_cold_ambient_filtered_and_warm_noop_does_not_extend_window() -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner([["noop"]])
        service = AsyncMock(spec=DecisionService)
        service.request.return_value = {"answers": {"addressed_to_agent": {"type": "noul", "noul": 0.05}}}
        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            service=service,
            on_trace=lambda _vid, rec: traces.append(rec),
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
        ):
            await loop.start()
            try:
                # Cold ambient speech filtered by Jev without calling planner.
                await loop.submit_speech("Nice weather outside", wait=True)
                assert len(planner.calls) == 0
                assert traces[-1]["outcome"] == "ignored"
                assert not loop.is_warm

                # Once warm, ambient speech goes to planner which responds noop without refreshing warm clock.
                loop.note_external_action("Open calendar", "Opened Google Calendar")
                t_before = loop._last_interaction_at
                await asyncio.sleep(0.02)
                await loop.submit_speech("Hold on talking to someone", wait=True)
                assert len(planner.calls) == 1
                assert traces[-1]["outcome"] == "ignored"
                assert loop._last_interaction_at == t_before
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_mid_flight_redirection_interrupts_active_turn() -> None:
    async def run() -> None:
        started = asyncio.Event()

        class SlowThenFastPlanner(ScriptedLoopPlanner):
            async def stream_turn(
                self,
                text: str,
                *,
                system_prompt: str,
                frame: Frame | None = None,
                extra_frames: tuple[Frame, ...] = (),
            ) -> AsyncGenerator[str, None]:
                self.calls.append({"text": text})
                if len(self.calls) == 1:
                    started.set()
                    await asyncio.Event().wait()
                yield 'done "Month view"'

        planner = SlowThenFastPlanner([])
        statuses: list[str] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=statuses.append,
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
        ):
            await loop.start()
            try:
                await loop.submit_speech("Show me my week", wait=False)
                await asyncio.wait_for(started.wait(), timeout=1.0)
                await loop.submit_speech("Actually show month view", wait=True)
                assert planner.interrupted >= 1
                assert "Month view" in statuses[-1]
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_native_t3_receipt_and_send_confirmation() -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner(
            [
                ['native "t3 list Tandem"'],
                ['native "t3 send T1 Summarize progress"'],
            ]
        )
        t3_client = T3Code()
        t3_client.binary = "/fake/t3"
        t3_client.projects = {"Tandem": "proj_1"}
        t3_client.call = AsyncMock(
            return_value={
                "threads": [{"threadId": "th_1", "title": "Continuous", "status": "running", "model": "neon"}]
            }
        )
        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=False,
            stop=KillSwitch(),
            t3_client=t3_client,
            on_trace=lambda _vid, rec: traces.append(rec),
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "ask_user", AsyncMock(return_value=False)) as ask,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Send summary to Tandem thread", wait=True)
                # Tick 1 listed threads (allowed without confirmation); Tick 2 asked confirmation and denied!
                assert "Continuous" in planner.calls[1]["text"]
                ask.assert_awaited_once()
                assert ask.await_args is not None and "Summarize progress" in ask.await_args.args[0]
                assert traces[-1]["outcome"] == "denied"
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_repeat_guard_stops_stuck_loop() -> None:
    async def run() -> None:
        planner = ScriptedLoopPlanner([["press w"], ["press w"], ["press w"], ["press w"]])
        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            on_trace=lambda _vid, rec: traces.append(rec),
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
            patch.object(continuous, "POST_INPUT_CHANGE_TIMEOUT_S", 0.02),
        ):
            await loop.start()
            try:
                await loop.submit_speech("Show me my week", wait=True)
                assert posted.await_count == 3
                assert traces[-1]["outcome"] == "stuck"
            finally:
                await loop.stop_all()

    asyncio.run(run())


@pytest.mark.parametrize("transport", ["codex", "pi"])
def test_terra_first_run_without_vault_needs_a_wake_phrase_then_accepts_followups(
    monkeypatch, tmp_path, transport
) -> None:
    from argparse import Namespace

    monkeypatch.setenv("PATH", str(tmp_path))
    planner = ScriptedLoopPlanner([['done "Calendar"'], ['done "Week"']])
    provider = voice.PersistentTerraSession if transport == "codex" else voice.PiRpcPlanner

    async def events(*args, **kwargs):
        yield speech.SpeechEvent("final", "Here's Tandem running on Omarchy.", 0, 1)
        yield speech.SpeechEvent("final", "What's on screen?", 0, 2)
        assert not planner.calls
        yield speech.SpeechEvent("final", "Hey, Tandem, what's on screen?", 0, 3)
        yield speech.SpeechEvent("final", "Which view?", 0, 4)

    async def listen(session, wav):
        await session.listen_continuous(None, None, voiced=any, replay=True)

    with (
        patch.object(provider, "warm", planner.warm),
        patch.object(provider, "stream_turn", planner.stream_turn),
        patch.object(voice, "speech_events", events),
        patch.object(voice, "listen_with_parakeet", listen),
        patch.object(screen, "active_window", return_value=WINDOW),
        patch.object(screen, "screenshot", return_value=make_jpeg()),
        patch.object(screen, "accessible", return_value=[]),
        patch.object(perception, "command", return_value="[]"),
    ):
        args = Namespace(planner="terra", terra_transport=transport, live=False, notify=False, wav=None)
        asyncio.run(voice.run_voice(args))
    assert len(planner.calls) == 2
    assert "Which view?" in planner.calls[-1]["text"]


def test_voice_session_continuous_bridges_local_nav_to_warm_planner() -> None:
    async def run() -> None:
        voiced_chunk = b"\x00\x20" * (speech.CHUNK_BYTES // 2)
        silent_chunk = bytes(speech.CHUNK_BYTES)

        async def chunks() -> AsyncIterator[bytes]:
            for _ in range(3):
                for _ in range(6):
                    yield voiced_chunk
                for _ in range(speech.DEFAULT_PAUSE_FRAMES):
                    yield silent_chunk

        utterance_texts = iter(["Open my calendar.", "Show me my week.", "Stop listening."])
        tx = speech.BatchTranscriberAdapter(lambda _pcm: next(utterance_texts))
        planner = ScriptedLoopPlanner([['done "Week shown"']])
        statuses: list[str] = []
        session = voice.VoiceSession(
            live=True,
            planner=voice.TERRA,
            terra=None,
            status=statuses.append,
            loop_planner=planner,
        )
        session.drive = True
        service = AsyncMock(spec=DecisionService)
        session.service = service

        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(voice, "navigate", AsyncMock()) as nav,
        ):
            await session.listen_continuous(chunks(), tx, voiced=lambda c: c == voiced_chunk, replay=True)
            nav.assert_awaited_once()
            # Follow-up "Show me my week." skipped Jev (warm from local nav) and saw the local nav context!
            assert service.request.await_count == 0
            assert len(planner.calls) == 1
            assert "Open my calendar." in planner.calls[0]["text"]
            assert "Week shown" in statuses
            assert session.stop.stopped

    asyncio.run(run())


def test_stateless_stream_planner_adapter_streams_fake_provider() -> None:
    async def run() -> None:
        adapter = stream_planner.StatelessStreamPlanner(FakeProvider(script='press w\ndone "ok"'))
        lines = [line async for line in adapter.stream_turn("Week", system_prompt="SYS")]
        assert lines == ["press w", 'done "ok"']
        assert adapter.has_thread

    asyncio.run(run())


def test_coordinate_click_over_delete_button_still_requires_confirmation() -> None:
    async def run() -> None:
        # WINDOW at=[100,100], size=[1024,640], frame=(320,200).
        # Button at x=140, y=120, w=100, h=36 -> scaled center ~(28, 12) in 320x200 frame.
        planner = ScriptedLoopPlanner([["click 28 12"]])
        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            on_trace=lambda _vid, rec: traces.append(rec),
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[make_button("Delete")])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "ask_user", AsyncMock(return_value=False)) as ask,
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
        ):
            await loop.start()
            try:
                await loop.watcher.refresh_now()
                for _ in range(20):
                    latest = loop.watcher.latest()
                    if latest is not None and latest.table.elements:
                        break
                    await asyncio.sleep(0.02)
                await loop.submit_speech("Click that", wait=True)
                ask.assert_awaited_once()
                posted.assert_not_awaited()
                assert traces[-1]["outcome"] == "denied"
            finally:
                await loop.stop_all()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 5. Audio Front-End & Pause Detection (tandem/audio_filter.py, tandem/speech.py)
# ---------------------------------------------------------------------------


def test_highpass_attenuates_60hz_fan_hum_and_preserves_voice_band() -> None:
    import math
    from array import array

    def sine_pcm(freq_hz: float, n_samples: int = 8000, amp: float = 0.25) -> bytes:
        return array(
            "h",
            (round(amp * 32767 * math.sin(2.0 * math.pi * freq_hz * i / 16000.0)) for i in range(n_samples)),
        ).tobytes()

    hpf_hum = audio_filter.HighPassFilter(cutoff_hz=120.0)
    # Feed in 32 ms chunks; measure after settle.
    hum_pcm = sine_pcm(60.0)
    hum_rms = 0.0
    for i in range(0, len(hum_pcm), speech.CHUNK_BYTES):
        _, hum_rms = hpf_hum.process(hum_pcm[i : i + speech.CHUNK_BYTES])

    hpf_voice = audio_filter.HighPassFilter(cutoff_hz=120.0)
    voice_pcm = sine_pcm(1000.0)
    voice_rms = 0.0
    for i in range(0, len(voice_pcm), speech.CHUNK_BYTES):
        _, voice_rms = hpf_voice.process(voice_pcm[i : i + speech.CHUNK_BYTES])

    expected_rms = 0.25 / math.sqrt(2.0)
    attenuation_db = 20.0 * math.log10(expected_rms / max(hum_rms, 1e-9))
    voice_loss_db = abs(20.0 * math.log10(expected_rms / max(voice_rms, 1e-9)))
    assert attenuation_db > 18.0
    assert voice_loss_db < 0.5


def test_adaptive_voice_gate_tracks_ramping_fan_noise_and_rejects_floor_blips() -> None:
    gate = audio_filter.AdaptiveVoiceGate()
    # Warm up on steady fan noise (-43 dBFS ~ 0.007 RMS).
    for _ in range(20):
        assert gate.evaluate(0.02, 0.007, active=False) is False
    # Borderline VAD at fan floor energy does not trigger onset.
    assert gate.evaluate(0.60, 0.0075, active=False) is False
    # Real speech (+8 dB above fan floor) triggers onset and stays active.
    assert gate.evaluate(0.60, 0.018, active=False) is True
    assert gate.evaluate(0.50, 0.014, active=True) is True
    # When speaker stops and energy drops back to fan floor, speech ends cleanly.
    assert gate.evaluate(0.50, 0.0072, active=True) is False


def test_speech_events_ignores_single_frame_click_during_pause_and_resets_empty_hearing() -> None:
    voiced_chunk = b"\x00\x20" * (speech.CHUNK_BYTES // 2)
    silent_chunk = bytes(speech.CHUNK_BYTES)

    async def audio_with_click_in_pause() -> AsyncIterator[bytes]:
        for _ in range(6):
            yield voiced_chunk
        # 5 silent frames, 1 isolated click blip, 5 silent frames -> still finishes in 11 frames!
        for _ in range(5):
            yield silent_chunk
        yield voiced_chunk
        for _ in range(5):
            yield silent_chunk

    async def run_click() -> None:
        statuses: list[str] = []
        tx = speech.BatchTranscriberAdapter(lambda _pcm: "Show my week")
        events = [
            e
            async for e in speech.speech_events(
                audio_with_click_in_pause(),
                tx,
                voiced=lambda c: c == voiced_chunk,
                status=statuses.append,
            )
        ]
        assert [e.kind for e in events] == ["onset", "final"]
        assert events[-1].text == "Show my week"

    asyncio.run(run_click())

    async def run_empty() -> None:
        statuses: list[str] = []
        tx = speech.BatchTranscriberAdapter(lambda _pcm: "")
        events = [
            e
            async for e in speech.speech_events(
                audio_with_click_in_pause(),
                tx,
                voiced=lambda c: c == voiced_chunk,
                status=statuses.append,
                idle_status="Listening",
            )
        ]
        assert [e.kind for e in events] == ["onset", "empty"]
        assert statuses == ["Hearing speech", "Listening"]

    asyncio.run(run_empty())


def test_parakeet_stream_transcriber_leases_fresh_stream_per_utterance() -> None:
    opened = 0

    class OneShotStream:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.closed = False
            self.chunks = 0

        def feed(self, pcm: Any) -> None:
            assert not self.closed, "stream has been reset"
            self.chunks += 1

        def finalize(self) -> None:
            assert not self.closed, "stream has been reset"

        def reset(self) -> None:
            self.closed = True

        def text(self) -> Any:
            return type("T", (), {"full": f"utterance {self.idx}"})()

    def factory() -> OneShotStream:
        nonlocal opened
        opened += 1
        return OneShotStream(opened)

    with speech.ParakeetStreamTranscriber(factory) as tx:
        assert tx.feed(b"\x00\x10" * 16) == "utterance 1"
        assert tx.finalize() == "utterance 1"
        assert tx.feed(b"\x00\x10" * 16) == "utterance 2"
        assert tx.finalize() == "utterance 2"
    assert opened == 2


# ---------------------------------------------------------------------------
# 6. Pre-Click Pixel Patch Guard, Speech-Onset Hold, EarlierScreens & PiRpcPlanner
# ---------------------------------------------------------------------------


def _image_with_box(base_color: str, box: tuple[int, int, int, int] | None = None, box_color: str = "red") -> bytes:
    img = Image.new("RGB", (320, 200), base_color)
    if box is not None:
        from PIL import ImageDraw

        ImageDraw.Draw(img).rectangle(box, fill=box_color)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def test_pixel_patch_changed_detects_local_popup_and_ignores_distant_changes() -> None:
    base = Frame(_image_with_box("white"), 320, 200, 1.0)
    far_change = Frame(_image_with_box("white", (250, 150, 310, 195), "black"), 320, 200, 2.0)
    near_popup = Frame(_image_with_box("white", (40, 40, 80, 80), "red"), 320, 200, 3.0)

    assert perception.pixel_patch_changed(base, far_change, 60, 60) is False
    assert perception.pixel_patch_changed(base, near_popup, 60, 60) is True


def test_earlier_screens_keeps_distinct_apps_and_excludes_password_windows() -> None:
    memory = perception.EarlierScreens()
    f_cal = Frame(_image_with_box("white", (0, 0, 160, 200), "blue"), 320, 200, 1.0)
    f_mail = Frame(_image_with_box("black", (0, 0, 320, 100), "green"), 320, 200, 2.0)
    f_pw = Frame(_image_with_box("red"), 320, 200, 3.0, meta={"password": True})
    f_t3 = Frame(_image_with_box("yellow"), 320, 200, 4.0)

    assert memory.observe(f_cal, "calendar") == []
    assert [s.app for s in memory.observe(f_mail, "mail")] == ["calendar"]
    assert memory.observe(f_pw, "login") == []
    earlier = memory.observe(f_t3, "t3")
    assert [s.app for s in earlier] == ["calendar"]  # password frame excluded, prior distinct app retained


def test_continuous_loop_drops_click_and_reply_when_target_pixels_change() -> None:
    async def run() -> None:
        base_jpg = _image_with_box("white")
        popup_jpg = _image_with_box("white", (40, 40, 80, 80), "red")

        class PopupMidStreamPlanner(ScriptedLoopPlanner):
            def __init__(self, watcher: perception.ScreenWatcher) -> None:
                super().__init__([])
                self.watcher = watcher

            async def stream_turn(
                self,
                text: str,
                *,
                system_prompt: str,
                frame: Frame | None = None,
                extra_frames: tuple[Frame, ...] = (),
            ) -> AsyncGenerator[str, None]:
                self.calls.append({"text": text})
                if len(self.calls) == 1:
                    # Simulate a surprise popup appearing right over (60, 60) before line 1 executes!
                    current = self.watcher.latest()
                    assert current is not None
                    new_frame = Frame(popup_jpg, 320, 200, 2.0)
                    self.watcher.session.ring.push(new_frame)
                    self.watcher._view = screen.Snapshot(current.window, new_frame, current.table, current.tokens)
                    yield "click 60 60"
                    yield 'type "should not run"'
                else:
                    yield 'done "Adapted after popup"'

        traces: list[dict[str, Any]] = []
        loop = continuous.ContinuousLoop(
            planner=ScriptedLoopPlanner([]),
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            on_trace=lambda _vid, rec: traces.append(rec),
            require_addressed_when_cold=False,
        )
        planner = PopupMidStreamPlanner(loop.watcher)
        loop.planner = planner

        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=(base_jpg, (320, 200)))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Click the button", wait=True)
                posted.assert_not_awaited()
                assert len(planner.calls) == 2
                assert "pixels changed under target" in planner.calls[1]["text"]
                assert traces[-1]["outcome"] == "done"
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_continuous_loop_holds_input_immediately_on_speech_onset() -> None:
    async def run() -> None:
        gate_release = asyncio.Event()
        turn_started = asyncio.Event()

        class PausingPlanner(ScriptedLoopPlanner):
            async def stream_turn(
                self,
                text: str,
                *,
                system_prompt: str,
                frame: Frame | None = None,
                extra_frames: tuple[Frame, ...] = (),
            ) -> AsyncGenerator[str, None]:
                turn_started.set()
                await gate_release.wait()
                yield "click 60 60"

        planner = PausingPlanner([])
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            require_addressed_when_cold=False,
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg("white"))),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Click there", wait=False)
                await asyncio.wait_for(turn_started.wait(), timeout=1.0)
                # User starts speaking ("Wait, stop...") -> hold fires BEFORE the click can land!
                await loop.on_speech_onset()
                gate_release.set()
                if loop._active_task is not None:
                    await loop._active_task
                posted.assert_not_awaited()
                assert planner.interrupted >= 1
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_pi_rpc_planner_streams_lines_elides_images_and_tracks_cache() -> None:
    class FakePiTransport:
        def __init__(self, scripts: list[list[dict[str, Any]]]) -> None:
            self.scripts = list(scripts)
            self.sent: list[dict[str, Any]] = []
            self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def start(self) -> None:
            return None

        async def send(self, payload: dict[str, Any]) -> None:
            self.sent.append(payload)
            if payload.get("type") == "prompt":
                await self._queue.put(
                    {
                        "id": payload["id"],
                        "type": "response",
                        "command": "prompt",
                        "success": True,
                        "data": {"disposition": "started"},
                    }
                )
                for ev in self.scripts.pop(0) if self.scripts else []:
                    await self._queue.put(ev)
            elif payload.get("type") == "abort":
                await self._queue.put({"id": payload["id"], "type": "response", "command": "abort", "success": True})

        async def recv(self) -> dict[str, Any] | None:
            return await self._queue.get()

        async def close(self) -> None:
            await self._queue.put(None)

        def stderr_tail(self) -> str:
            return ""

    async def run() -> None:
        scripts = [
            [
                {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "press w\nclick "}},
                {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "120 80\n"}},
                {
                    "type": "message_end",
                    "message": {"usage": {"input": 950, "cacheRead": 0, "output": 11}},
                },
                {"type": "agent_settled"},
            ],
            [
                {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": 'done "Week"'}},
                {
                    "type": "message_end",
                    "message": {"usage": {"input": 40, "cacheRead": 950, "output": 5}},
                },
                {"type": "agent_settled"},
            ],
        ]
        transport = FakePiTransport(scripts)
        planner = pi_planner.PiRpcPlanner(
            model="zai/glm-5.3-flash",
            thinking="off",
            transport_factory=lambda _argv, _cwd: transport,
        )
        jpg, (w, h) = make_jpeg("white")
        frame = Frame(jpg, w, h, 1.0)
        try:
            lines1 = [line async for line in planner.stream_turn("Show week", system_prompt="SYS", frame=frame)]
            assert lines1 == ["press w", "click 120 80"]
            assert planner.last_metrics.sent_image is True
            assert planner.last_metrics.input_tokens == 950

            lines2 = [line async for line in planner.stream_turn("Next", system_prompt="SYS", frame=frame)]
            assert lines2 == ['done "Week"']
            assert planner.last_metrics.sent_image is False
            assert planner.last_metrics.cached_tokens == 950
            assert "images" in transport.sent[0]
            assert "images" not in transport.sent[1]
        finally:
            await planner.close()

    asyncio.run(run())


def test_recall_is_read_only_and_timed_separately_from_input() -> None:
    async def run() -> None:
        class VisionPlanner(ScriptedLoopPlanner):
            image_history = 2

        planner = VisionPlanner([["wait 1"], ["wait 1"], ["recall 1", "press w"], ["press right"], ['done "ok"']])
        traces = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            on_trace=lambda _, rec: traces.append(rec),
        )
        with (
            patch.object(screen, "active_window", AsyncMock(return_value=WINDOW)),
            patch.object(screen, "screenshot", AsyncMock(return_value=make_jpeg())),
            patch.object(screen, "accessible", AsyncMock(return_value=[])),
            patch.object(perception, "command", AsyncMock(return_value="[]")),
            patch.object(continuous, "execute_input", AsyncMock()) as posted,
        ):
            await loop.start()
            try:
                await loop.submit_speech("Hey Tandem, next week", stt_ms=12, wait=True)
                assert posted.await_count == 1
                assert planner.calls[3]["extra_frames"] == (planner.calls[0]["frame"],)
                assert "Recalled #1" in planner.calls[3]["text"]
                assert "Current #4" in planner.calls[3]["text"]
                assert not planner.calls[4]["extra_frames"]
                trace = traces[-1]
                assert 12 <= trace["first_action_ms"] < trace["first_input_ms"] <= trace["total_after_detection_ms"]
                assert "first_screen_change_ms" not in trace
                assert trace["ticks"][3]["feedback_ms"] >= 0
                assert trace["ticks"][2]["recalled"] == 1
            finally:
                await loop.stop_all()

    asyncio.run(run())


def test_recall_cannot_restore_a_protected_or_expired_screen() -> None:
    from tandem.screenshot_recovery import ScreenshotRecovery

    history = ScreenshotRecovery(2)
    frame = Frame(b"screen", 20, 10, 1, label="editor")
    for tick in range(1, 9):
        history.observe(tick, frame, ())
    assert not history.request("recall 1")
    assert history.request("recall 4")
    frame.meta["password"] = True
    assert history.observe(9, frame, ()) == ("", ())
    assert not history.request("recall 4")
    frame.meta.clear()
    for limit in (0, 1):
        restricted = ScreenshotRecovery(limit)
        restricted.observe(1, frame, ())
        assert not restricted.request("recall 1")


def test_latency_uses_first_changed_frame_and_includes_speech_pause() -> None:
    from tandem.latency import RequestLatency

    times = RequestLatency(10.0, speech_end=9.648)
    frame = Frame(b"frame", 10, 20, 10)
    snapshot = screen.Snapshot(WINDOW, frame, continuous.ElementTable("test", 1, 10, 20, {}), {})
    times.observe(snapshot)
    assert times.change_ms is None
    times.dispatch_ms = 250
    times.dispatch_t = 10.25
    times.observe(snapshot)  # Accessibility refresh of the last pre-dispatch image.
    assert times.change_ms is None
    frame.t = 10.27
    frame.changed = False
    times.observe(snapshot)
    frame.changed = True
    record = {}
    with patch("tandem.latency.perf_counter", side_effect=[10.3, 11]):
        times.observe(snapshot)
        times.observe(snapshot)
        times.report(record)
    assert record["first_screen_change_ms"] == 300
    assert record["after_speech_ms"] == {"first_input_ms": 602, "first_screen_change_ms": 652, "total_ms": 1352}


def test_pi_durable_recall_replaces_previous_image_on_warm_turn() -> None:
    async def run() -> None:
        transport = AsyncMock()
        transport.recv.side_effect = [{"type": "agent_settled"}] * 3
        planner = pi_planner.PiRpcPlanner(model="test", thinking="low", transport_factory=lambda *_: transport)
        planner.image_history = 2
        old, previous, current = [Frame(data, 20, 20, 1) for data in (b"old", b"prev", b"now")]
        for frame in (previous, current, Frame(b"secret", 20, 20, 2, meta={"password": True})):
            async for _ in planner.stream_turn("test", system_prompt="sys", frame=frame, extra_frames=(previous, old)):
                pass
        sent = [call.args[0] for call in transport.send.await_args_list]
        assert [image["data"] for image in sent[1]["images"]] == [old.b64(), current.b64()]
        assert "images" not in sent[2]
        await planner.close()

    asyncio.run(run())


def test_recall_accepts_displayed_number_and_does_not_substitute_another_app() -> None:
    from tandem.screenshot_recovery import ScreenshotRecovery

    recovery = ScreenshotRecovery(2)
    old = Frame(b"old", 20, 10, 1)
    recovery.observe(1, old, ())
    assert recovery.request("recall #1")
    old.meta["password"] = True
    label, extras = recovery.observe(2, Frame(b"now", 20, 10, 2), (Frame(b"other app", 20, 10, 0),))
    assert not extras
    assert "Recall unavailable" in label and "Available:" not in label


def test_microphone_clock_starts_on_first_voiced_chunk_and_times_input_hold() -> None:
    from tandem.latency import RequestLatency

    async def chunks() -> AsyncIterator[bytes]:
        for value in (1, 1, 0, 1):
            yield bytes([value]) * speech.CHUNK_BYTES

    async def run() -> None:
        tx = speech.BatchTranscriberAdapter(lambda _: "Next")
        with patch.object(speech, "perf_counter", side_effect=[1, 1.032, 1.034, 1.096, 1.11]):
            events = [e async for e in speech.speech_events(chunks(), tx, voiced=any, pause_frames=2)]
        onset, final = events
        assert onset.speech_start == 1
        assert final.hearing_ms == 34
        assert final.speech_end == 1.032 and final.detected == 1.096
        loop = continuous.ContinuousLoop(
            planner=ScriptedLoopPlanner([]), names={}, live=True, drive=True, stop=KillSwitch()
        )
        loop._active_task = asyncio.create_task(asyncio.sleep(0))
        loop._latency = RequestLatency(0)
        with patch.object(continuous, "perf_counter", return_value=1.036):
            await loop.on_speech_onset(onset.speech_start)
        assert loop._speaking_hold and loop._latency.hold_ms == 36
        await loop._active_task

    asyncio.run(run())


@pytest.mark.parametrize("suffix", ["", '\ntype "stale"\ndone "wrong"\n'])
def test_durable_app_switch_keeps_worker_and_discards_old_commands(suffix: str) -> None:
    from tandem.durable_planner import DurablePlanner

    async def run() -> None:
        transport = AsyncMock()
        events = []
        for reply in ['done "448"', 'open "Write"' + suffix, 'done "Ready"']:
            events.extend(
                [
                    {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": reply}},
                    {"type": "message_end", "message": {"usage": {"input": 120, "output": 9}}},
                    {"type": "agent_settled"},
                ]
            )
        transport.recv.side_effect = events
        planner = DurablePlanner("go", "test", cwd=".", image_history=1)
        planner._factory = lambda *_: transport
        traces = []
        loop = continuous.ContinuousLoop(
            planner=planner,
            names={},
            live=True,
            drive=True,
            stop=KillSwitch(),
            speculative_branching=False,
            on_trace=lambda _, record: traces.append(record),
        )
        with (
            patch.object(screen, "active_window", return_value=WINDOW),
            patch.object(screen, "screenshot", return_value=make_jpeg()),
            patch.object(screen, "accessible", return_value=[]),
            patch.object(perception, "command", return_value="[]"),
            patch.object(continuous, "execute_input") as posted,
            patch.object(loop.watcher, "wait_for_change", return_value=None),
        ):
            await loop.start()
            try:
                await loop.submit_speech("Hey Tandem, what is 32 times 14?", wait=True)
                await loop.submit_speech("Put that answer in Write", wait=True)
                transport.start.assert_awaited_once()
                transport.close.assert_not_awaited()
                assert [call.args[0].raw for call in posted.await_args_list] == ['open "Write"']
                assert planner.last_metrics.thread_turns == 3
                assert traces[-1]["summary"] == "Ready"
                assert traces[-1]["usage"]["planner"]["output_tokens"] == 18
                prompts = [c.args[0] for c in transport.send.await_args_list]
                assert all(len(p["images"]) == 1 for p in prompts)
                assert 'open "Write" -> ok' in prompts[-1]["message"]
                assert "stale" not in prompts[-1]["message"]
            finally:
                await loop.stop_all()
        transport.close.assert_awaited_once()
        assert not planner.has_thread

    asyncio.run(run())
