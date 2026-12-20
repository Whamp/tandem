"""Exercise voice navigation without a microphone, network or desktop input."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from brain_host import as_brain_host

from freefall.safety.killswitch import KillSwitch
from tandem import feedback, intent, omarchy, voice


@pytest.fixture(autouse=True)
def linux_voice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    apps = tmp_path / ".local/share/applications"
    apps.mkdir(parents=True)
    (apps / "Google Calendar.desktop").write_text("[Desktop Entry]\nStartupWMClass=calendar\n")


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("Hey Tandem, open my calendar.", ["Google Calendar"]),
        ("Hey Tandem, open my browser.", ["Browser"]),
        ("Okay, Tandem. Open my browser.", ["Browser"]),
        ("Please switch to workspace 3 and then show my messages.", ["Workspace 3", "Google Messages"]),
        ("Could you switch to the browser please?", ["Browser"]),
        ("Don't open my calendar", []),
        ("Open my calendar and send an email", []),
        ("I said open my calendar", []),
        ("Open my calendar, no, open my messages", []),
        ("Open my email", []),
        ("Open Google Mail.", ["Gmail"]),
        ("Go to workspace number three.", ["Workspace 3"]),
        ("Go to workspace number 10.", ["Workspace 10"]),
        ("Go to workspace free.", []),
    ],
)
def test_complete_requests(words: str, expected: list[str], tmp_path: Path) -> None:
    assert intent.navigation_plan(intent.normalize_voice(words), intent.app_names(tmp_path / "none")) == expected


def test_personal_names_are_data(tmp_path: Path) -> None:
    path = tmp_path / "apps.json"
    path.write_text('{"email":"Proton Mail"}')
    assert intent.navigation_plan("show my email", intent.app_names(path)) == ["Proton Mail"]
    path.write_text('{"email":"run a script"}')
    with pytest.raises(ValueError):
        intent.app_names(path)


def test_continuous_audio_and_voice_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", str(tmp_path))

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(5):
            for _ in range(12):
                yield b"\x00\x21" * (voice.CHUNK // 2)
            for _ in range(30):
                yield bytes(voice.CHUNK)

    words = iter(["Open my calendar.", "That was fun.", "Switch to workspace 3.", "Stop listening."])
    feedback: list[str] = []
    session = voice.VoiceSession(live=False, planner="", terra=None, status=feedback.append)
    with patch.object(omarchy.Destination, "activate") as activate:
        asyncio.run(session.listen(chunks(), lambda _: next(words), voiced=lambda frame: any(frame), replay=True))
        activate.assert_not_awaited()
    assert session.stop.stopped
    assert feedback == [
        "Hearing speech",
        "Would open Google Calendar",
        "Hearing speech",
        "No command recognized",
        "Hearing speech",
        "Would open Workspace 3",
        "Hearing speech",
    ]
    rows = [json.loads(p.read_text())["data"] for p in tmp_path.rglob("*.jsonl")]
    assert sorted(r["plan"] for r in rows) == [["Google Calendar"], ["Workspace 3"]]
    assert all(r["source"] == "wav" for r in rows)
    assert all(r["outcome"] == "dry-run" and not r["steps"][0]["verified"] for r in rows)


@pytest.mark.parametrize("stop", ["Stop listening.", "Stop, please."])
def test_voice_stop_interrupts_pending_plan(stop: str) -> None:
    started = asyncio.Event()

    async def chunks() -> AsyncIterator[bytes]:
        for i in range(2):
            if i:
                await asyncio.wait_for(started.wait(), 1)
            for _ in range(12):
                yield b"\x00\x21" * (voice.CHUNK // 2)
            for _ in range(30):
                yield bytes(voice.CHUNK)

    async def planning(*args: object) -> None:
        started.set()
        await asyncio.Event().wait()

    session = voice.VoiceSession(live=True, planner="terra", terra=None)
    words = iter(["Open my mystery app.", stop])
    with patch.object(voice, "assist", planning), patch.object(voice, "navigate") as navigate:
        asyncio.run(session.listen(chunks(), lambda _: next(words), voiced=lambda frame: any(frame), replay=False))
        navigate.assert_not_awaited()
        assert session.stop.stopped


def test_verify_new_state_twice() -> None:
    target = omarchy.destination("Browser")
    step = {}
    with (
        patch.object(
            omarchy.Destination, "current", side_effect=["other", "chromium", "other", "chromium", "chromium"]
        ) as read,
        patch.object(omarchy.Destination, "activate") as activate,
    ):
        asyncio.run(omarchy.navigate(target, KillSwitch(), True, step))
        assert read.await_count == 5 and step["verified"]
        activate.assert_awaited_once()


def test_no_press_after_stop_or_denial() -> None:
    stop = KillSwitch()
    client = omarchy.NavigationClient(omarchy.destination("T3 Code"), stop, True)
    with patch.object(omarchy.Destination, "activate") as activate:
        with patch.object(omarchy.WireGate, "finalize", new_callable=AsyncMock) as gate:
            gate.return_value.action = "deny"
            gate.return_value.reason = "denied"
            with pytest.raises(RuntimeError, match="denied"):
                asyncio.run(client.dispatch())
        stop.trigger("off")
        with pytest.raises(RuntimeError):
            asyncio.run(client.dispatch())
        activate.assert_not_awaited()


def test_explicit_mail_names_override_ambiguous_speech(tmp_path: Path) -> None:
    path = tmp_path / "apps.json"
    path.write_text('{"my email":"Proton Mail","protonmail":"Proton Mail"}')
    names = intent.app_names(path)
    for phrase in ("my email", "proton mail", "protonmail"):
        assert intent.navigation_plan("open " + phrase, names) == ["Proton Mail"]
    for phrase in ("gmail", "g mail", "google mail"):
        assert intent.navigation_plan("open " + phrase, names) == ["Gmail"]
    assert intent.navigation_plan("open email", names) == []


def test_room_noise_does_not_hold_command_open() -> None:
    room = b"\x00\x02" * (voice.CHUNK // 2)
    speech = b"\x00\x03" * (voice.CHUNK // 2)

    async def stream() -> AsyncIterator[bytes]:
        for chunk in [room] * 25 + [speech] * 4 + [room] * 5 + [speech] * 6 + [room] * voice.PAUSE_FRAMES:
            yield chunk

    async def collect() -> list[bytes]:
        return [audio async for audio in voice.utterances(stream(), lambda frame: frame == speech, lambda _: None)]

    assert asyncio.run(collect()) == [room * 8 + speech * 4 + room * 5 + speech * 6 + room * voice.PAUSE_FRAMES]


def test_failure_note_links_to_microphone_trace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", str(tmp_path))
    assert "No recent" in feedback.flag("")
    session = voice.VoiceSession(live=False, planner="", terra=None)
    asyncio.run(session.handle("Show me my tabs.", 70, False))
    asyncio.run(session.handle("Open my browser.", 50, True))
    assert "Show me my tabs." in feedback.flag("Nothing happened")
    note = json.loads(next(tmp_path.rglob("feedback-*.jsonl")).read_text())["data"]
    request = json.loads(next(tmp_path.rglob(f"voice-{note['voice_id']}.jsonl")).read_text())
    assert request["data"]["outcome"] == note["outcome"] == "unresolved"
    assert note["label"] == "failure" and note["note"] == "Nothing happened"
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", "")
    assert "off" in feedback.flag("")


def test_followup_waits_for_the_first_request() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    seen: list[str] = []

    async def handle(words: str, duration: int, replay: bool) -> None:
        seen.append(words)
        if len(seen) == 1:
            started.set()
            await release.wait()
        else:
            finished.set()

    async def phrases(*args: object) -> AsyncIterator[bytes]:
        yield b"first"
        await asyncio.wait_for(started.wait(), 1)
        yield b"second"
        assert seen == ["Show my tabs"]
        release.set()
        await asyncio.wait_for(finished.wait(), 1)
        yield b"stop"

    session = voice.VoiceSession(live=True, planner=voice.TERRA, terra=None)
    speech = iter(["Show my tabs", "Which one is active?", "Stop listening"])
    with patch.object(voice, "utterances", phrases), patch.object(session, "handle", handle):
        asyncio.run(session.listen(phrases(), lambda _: next(speech), voiced=any, replay=False))
    assert session.stop.stopped and seen == ["Show my tabs", "Which one is active?"]


@pytest.mark.parametrize("legacy", [False, True])
def test_fireworks_voice_uses_low_effort_without_live_input(monkeypatch, legacy):
    from argparse import Namespace

    async def check_session(session, wav):
        assert not session.live
        assert session.service.prefix == []
        assert session.planner == "deepseek-v4p1-flash-1214"
        if legacy:
            assert isinstance(session.legacy_provider, voice.FireworksPlanner)
            assert session.legacy_provider.reasoning_effort == "low"
        else:
            assert isinstance(session.loop_planner, voice.DurablePlanner)
            assert session.loop_planner.provider == "fireworks"
            assert session.loop_planner.thinking == "low"
            assert session.loop_planner.image_history is None
            assert session.loop_planner.supports_images
            assert session.loop_planner.model == "accounts/fireworks/models/deepseek-v4p1-flash-1214"

    monkeypatch.setattr(voice.DecisionService, "start", AsyncMock())
    monkeypatch.setattr(voice.DurablePlanner, "warm", AsyncMock())
    monkeypatch.setattr(voice, "listen_with_parakeet", check_session)
    args = Namespace(planner="fireworks", legacy_loop=legacy, live=False, notify=False, wav=None)
    asyncio.run(voice.run_voice(args))
