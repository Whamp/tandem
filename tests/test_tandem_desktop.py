"""Exercise the real Freefall command loop with fake windows, input and decisions."""

import asyncio
import io
from unittest.mock import AsyncMock, patch

import pytest
from brain_host import as_brain_host
from PIL import Image

from freefall.decide.base import Answer
from freefall.providers.fake import FakeProvider
from freefall.safety.killswitch import KillSwitch
from tandem import desktop, inputs, screen
from tandem.decisions import ControlPointer, DecisionService

WINDOW = dict(pid=42, address="0x12", title="Scratch", at=[100, 100], size=[600, 400], **{"class": "Garden"})


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TANDEM_TRACE_BUCKET", "")
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError("Unexpected real input"))
    )


def image():
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buf, "JPEG")
    return buf.getvalue(), (300, 200)


def button(label, x=140):
    return dict(
        role="button", label=label, element_token="s1:1", actions=["press"], frame=dict(x=x, y=120, w=100, h=36)
    )


async def client_with(elements, live=True, drive=False):
    client = desktop.OmarchyClient(
        dict(transcript="Can I borrow a spade?", steps=[], live=live), {}, KillSwitch(), lambda _: None, drive
    )
    with (
        patch.object(screen, "active_window", return_value=WINDOW),
        patch.object(screen, "screenshot", return_value=image()),
        patch.object(screen, "accessible", return_value=elements),
    ):
        await client.refresh()
    return client


def test_freefall_streaming_dry_run_uses_window_frame_and_control():
    async def run():
        client = await client_with([button("Tool lending")], live=False)
        decider = AsyncMock()
        decider.decide.return_value = [Answer("step_done", "predicate", probability=0.1)]
        with (
            patch.object(desktop, "command", return_value="[]"),
            patch.object(client, "refresh", return_value=client.view),
            patch.object(desktop, "execute_input") as post,
        ):
            result = await client.run(FakeProvider(script='press #1\ndone "opened"'), decider, "")
        post.assert_not_awaited()
        assert result.startswith("Dry run") and "press #1" in result
        assert "Tool lending" in client.record["events"][0]["context"]
        assert client.record["steps"][0]["posted"] is False

    asyncio.run(run())


@pytest.mark.parametrize("confidence,missing,expected", [(0.97, False, 1), (0.52, False, 0), (0.99, True, 0)])
def test_unseen_target_beyond_first_nineteen_goes_through_brain(confidence, missing, expected):
    async def run():
        items = [button(f"Item {i}") for i in range(28)] + [button("Tool lending")]
        client = await client_with(items)
        assert client.view
        decider = AsyncMock()
        choice = "NONE" if missing else client.view.table.lines()[-1]
        decider.decide.return_value = [Answer("pick", "choice", choice=choice, probabilities={choice: confidence})]
        brain = client.session.brain(model=FakeProvider())
        brain.pointer = ControlPointer(client.session.elements, decider)
        with patch.object(desktop, "execute_input") as post, patch.object(client, "refresh", return_value=client.view):
            await brain.raw(['point "Can I borrow a spade?"'])
        assert post.await_count == expected
        assert len(decider.decide.await_args.args[0][0].options) == 30
        if expected:
            assert post.await_args
            assert post.await_args.args[0].args["el"] == 29

    asyncio.run(run())


@pytest.mark.parametrize("approved", [True, False])
def test_real_freefall_confirmation_decides_whether_to_post(approved):
    async def run():
        client = await client_with([button("Delete")])
        brain = client.session.brain(model=FakeProvider())
        with (
            patch.object(desktop, "ask_user", return_value=approved) as ask,
            patch.object(desktop, "execute_input") as post,
            patch.object(client, "refresh", return_value=client.view),
        ):
            await brain.raw(["press #1"])
        ask.assert_awaited_once()
        assert post.await_count == int(approved)

    asyncio.run(run())


def test_changed_focus_blocks_input_and_private_controls_are_omitted():
    async def run():
        client = await client_with([button("Help"), dict(button("secret"), is_password=True), button("outside", x=900)])
        assert client.view and len(client.view.table) == 1
        assert client.view.position(45, 19) == (190, 138)
        brain = client.session.brain(model=FakeProvider())
        with (
            patch.object(inputs, "active_window", return_value=dict(WINDOW, address="0x77")),
            patch.object(inputs, "cua") as post,
        ):
            await brain.raw(["press #1"])
        post.assert_not_awaited()
        assert "focus changed" in client.record["steps"][0]["error"]

    asyncio.run(run())


def test_drive_guard_and_wtype():
    async def run():
        client = await client_with([], drive=False)
        with pytest.raises(ValueError, match="consent"):
            client.session.validate_mode("drive")
        client = await client_with([], drive=True)
        brain = client.session.brain(model=FakeProvider())
        with (
            patch.object(inputs, "active_window", return_value=WINDOW),
            patch.object(inputs, "command") as cmd,
            patch.object(client, "refresh", return_value=client.view),
        ):
            await brain.raw(["press ctrl+shift+a"])
            cmd.assert_awaited_once_with("wtype", "-M", "ctrl", "-M", "shift", "-k", "a", "-m", "shift", "-m", "ctrl")

    asyncio.run(run())


def test_ambient_speech_skips_capture():
    service = AsyncMock(spec=DecisionService)
    service.request.return_value = {"answers": {"addressed_to_agent": {"type": "noul", "noul": 0.01}}}
    record = dict(transcript="I told her to open the door", live=True, steps=[])
    with patch.object(desktop, "capture") as capture:
        asyncio.run(desktop.assist(record, {}, None, KillSwitch(), print, "", service, True))
        capture.assert_not_awaited()
    assert record["outcome"] == "ignored"
