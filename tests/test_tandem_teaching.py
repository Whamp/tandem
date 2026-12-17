"""Hand off live requests to a demonstration without sending input, audio or network traffic."""

import asyncio
import json
from contextlib import nullcontext
from time import monotonic
from unittest.mock import AsyncMock, patch

import pytest

from freefall.decide.base import Answer
from tandem import feedback, gestures, teaching, voice


@pytest.fixture(autouse=True)
def local_only(tmp_path, monkeypatch):
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError("real subprocess")))
    monkeypatch.setattr(teaching, "observe_gestures", lambda *_: nullcontext())
    monkeypatch.setattr(teaching, "read_controls", AsyncMock())

    async def sample(events):
        events.append(dict(t=monotonic(), kind="frame", jpeg="after"))

    monkeypatch.setattr(teaching, "sample", sample)


def test_take_over_during_planning_and_resume_without_replaying_queue(tmp_path):
    session = voice.VoiceSession(live=True, planner=voice.TERRA, terra=None)
    teacher = teaching.Teacher(print)
    session.teacher = teacher
    started, cancelled, resumed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen = []

    async def plan(
        record, names, terra, stop, status, previous, service, drive, observe, addressed, t3_session, pending_controls
    ):
        addressed()
        seen.append(record["transcript"])
        if len(seen) == 1:
            teacher.initial = dict(t=monotonic() - 0.5, kind="frame", jpeg="before")
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                assert stop.stopped
                cancelled.set()
        else:
            record["outcome"] = "done"
            resumed.set()
        return "done"

    async def phrases(_, voiced, hearing):
        for message in ("Show tabs", "Queued follow up", "Open my browser", "New request", "Stop listening"):
            hearing("Hearing speech")
            yield message.encode()
            if message == "Show tabs":
                await started.wait()
            elif message == "Queued follow up":
                teacher.toggle()
                await cancelled.wait()
            elif message == "Open my browser":
                teacher.toggle()
                assert teacher.task
                await teacher.task
            elif message == "New request":
                await resumed.wait()

    async def run():
        with patch.object(voice, "utterances", phrases), patch.object(voice, "assist", plan):
            await asyncio.wait_for(session.listen(aiter_empty(), bytes.decode, voiced=any, replay=False), 2)
            teacher.stop_tail()

    asyncio.run(run())
    assert seen == ["Show tabs", "New request"]
    demo = json.loads(next(tmp_path.rglob("demonstration-*.jsonl")).read_text())
    flag = json.loads(next(tmp_path.rglob("feedback-*.jsonl")).read_text())["data"]
    assert flag["demonstration_id"] == demo["id"] and demo["data"]["voice_id"] == flag["voice_id"]
    original = json.loads(next(tmp_path.rglob(f"voice-{flag['voice_id']}.jsonl")).read_text())
    assert original["data"]["outcome"] == flag["outcome"] == "interrupted"
    events = demo["data"]["events"]
    assert events[0]["ms"] < 0 and events[0]["jpeg"] == "before"
    assert any(e.get("text") == "Open my browser" and e["kind"] == "narration" for e in events)
    assert events[-1]["jpeg"] == "after"


async def aiter_empty():
    yield b""


def test_ambient_speech_cannot_replace_last_failure():
    feedback.remember("real", dict(source="microphone", outcome="failed", transcript="Show tabs"))
    session = voice.VoiceSession(live=True, planner=voice.TERRA, terra=None)
    with patch("tandem.desktop.DesktopDecider.decide", return_value=[Answer("addressed", "binary", probability=0.01)]):
        asyncio.run(session.handle("nice weather", 100, False))
    assert json.loads(feedback.latest().read_text())["voice_id"] == "real"


@pytest.mark.parametrize("discard", [True, False])
def test_spoken_lesson_does_not_label_a_previous_request_as_failed(tmp_path, discard):
    feedback.remember("other", dict(source="microphone", outcome="done", transcript="Already done"))
    session = voice.VoiceSession(live=True, planner=voice.TERRA, terra=None)
    teacher = teaching.Teacher(print)
    session.teacher = teacher
    title = "Hey Tandem, let me show you how I sort my mail"

    async def phrases(_, voiced, hearing):
        for line in (title, "Open Gmail", "Discard demonstration" if discard else "Finish demonstration"):
            hearing("Hearing speech")
            yield line.encode()
        assert teacher.task
        await teacher.task

    with patch.object(voice, "utterances", phrases), patch.object(session, "handle") as handler:
        asyncio.run(session.listen(aiter_empty(), bytes.decode, voiced=any, replay=False))
        handler.assert_not_awaited()
    assert not list(tmp_path.rglob("feedback-*.jsonl"))
    files = list(tmp_path.rglob("demonstration-*.jsonl"))
    assert len(files) == int(not discard)
    if files:
        data = json.loads(files[0].read_text())["data"]
        assert data["transcript"] == title and "voice_id" not in data


def test_only_shortcuts_and_navigation_keys_become_events():
    assert gestures.shortcut({"LEFTCTRL", "RIGHTSHIFT"}, "A") == "CTRL+SHIFT+A"
    assert gestures.shortcut(set(), "TAB") == "TAB"
    assert gestures.shortcut({"LEFTMETA", "LEFTALT"}, "X") is None
    for char in "ABC123":
        assert gestures.shortcut(set(), char) is None
        assert gestures.shortcut({"LEFTSHIFT"}, char) is None


def test_recording_omits_password_windows_and_pairs_drags(tmp_path):
    events = [
        dict(t=0, kind="frame", window="login", jpeg="sensitive"),
        dict(t=1, kind="password", window="login"),
        dict(t=2, kind="frame", window="editor", jpeg="example"),
        dict(t=2.5, kind="down", button="left", cursor=dict(x=1, y=2)),
        dict(t=3, kind="up", button="left", cursor=dict(x=50, y=5)),
    ]
    teaching.save_demonstration({}, events, 1, 2000)
    raw = next(tmp_path.rglob("demonstration-*.jsonl")).read_text()
    assert "sensitive" not in raw and "example" in raw
    drag = json.loads(raw)["data"]["events"][-1]
    assert drag["gesture"] == "drag" and drag["start_ms"] == 1500 and drag["origin"] == dict(x=1, y=2)


def test_saved_correction_includes_only_latest_missed_follow_up(tmp_path):
    async def run():
        feedback.remember("week", dict(source="microphone", outcome="done", transcript="Show me my week"))
        session = voice.VoiceSession(live=True, planner=voice.TERRA, terra=None)
        teacher = session.teacher = teaching.Teacher(print)
        teacher.begin_request("week")
        ignored = Answer("addressed", "predicate", probability=0.01)
        with patch("tandem.desktop.DesktopDecider.decide", return_value=[ignored]):
            await session.handle("hello there", 80, False)
            await session.handle("What about next week?", 90, False)
        assert not list(tmp_path.rglob("voice-*.jsonl"))
        teacher.toggle()
        assert teacher.task
        teacher.toggle()
        await teacher.task
        assert teacher.ignored_speech is None

    asyncio.run(run())
    demo = json.loads(next(tmp_path.rglob("demonstration-*.jsonl")).read_text())["data"]
    assert demo["voice_id"] == "week"
    assert [e["text"] for e in demo["events"] if e["kind"] == "ignored_speech"] == ["What about next week?"]
