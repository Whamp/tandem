"""Exercise voice navigation without a microphone, network or desktop input."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from brain_host import as_brain_host

from freefall.safety.killswitch import KillSwitch
from tandem import intent, omarchy, voice


@pytest.fixture(autouse=True)
def linux_voice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    apps = tmp_path / ".local/share/applications"
    apps.mkdir(parents=True)
    (apps / "Google Calendar.desktop").write_text("[Desktop Entry]\nStartupWMClass=calendar\n")


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("Hey Tandem, open my calendar.", ["Google Calendar"]),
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
                yield b"\x00\x21" * 320
            for _ in range(30):
                yield bytes(640)

    words = iter(["Open my calendar.", "That was fun.", "Switch to workspace 3.", "Stop listening."])
    session = voice.VoiceSession(live=False, planner="", terra=None, notify=False)
    with patch.object(omarchy.Destination, "activate") as activate:
        asyncio.run(session.listen(chunks(), lambda _: next(words), replay=True))
        activate.assert_not_awaited()
    assert session.stop.stopped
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
                yield b"\x00\x21" * 320
            for _ in range(30):
                yield bytes(640)

    async def planning(*args: object) -> None:
        started.set()
        await asyncio.Event().wait()

    session = voice.VoiceSession(live=True, planner="terra", terra=None, notify=False)
    words = iter(["Open my mystery app.", stop])
    with patch.object(voice, "interpret_request", planning), patch.object(voice, "navigate") as navigate:
        asyncio.run(session.listen(chunks(), lambda _: next(words), replay=False))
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


def test_planner_cannot_introduce_destinations() -> None:
    with patch.object(intent, "plan", return_value='["Gmail","shell command"]') as plan:
        with pytest.raises(ValueError):
            asyncio.run(intent.interpret_request("show mail", {}, voice.DEEPSEEK, None))
        assert plan.await_args is not None
        assert plan.await_args.kwargs["effort"] == "low"
