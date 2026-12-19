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
from tandem import desktop, inputs, omarchy, screen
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
            patch.object(desktop, "active_window", return_value=WINDOW),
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


@pytest.mark.parametrize(
    ("key", "keysym"),
    [
        ("backspace", "BackSpace"),
        ("del", "Delete"),
        ("win", "Super_L"),
        ("alt", "Alt_L"),
        ("ctrl+/", "slash"),
        ("rightctrl+a", "a"),
    ],
)
def test_linux_key_translation(key, keysym):
    from freefall.act.keys import parse_combo

    args = inputs.key_command(parse_combo(key))
    assert args[args.index("-k") + 1] == keysym


def test_cancelled_drag_releases_only_the_owned_button():
    async def run():
        client = await client_with([], drive=True)
        assert client.view
        moves = []

        async def send(*args):
            moves.append(args)
            if args[-1] == "cursorpos":
                return '{"x":120,"y":120}'
            if args[-1] == "0x40":
                client.stop.trigger("takeover")
            return ""

        cmd = desktop.Command("drag", dict(x1=10, y1=10, x2=100, y2=90), "drag 10 10 100 90", 0)
        with patch.object(inputs, "command", send), patch.object(inputs, "active_window", return_value=WINDOW):
            with pytest.raises(RuntimeError, match="Stopped"):
                await inputs.drive_input(cmd, client.view, client.stop, client.held)
            await client.held.release()
        assert [m for m in moves if m[0] == "ydotool"] == [("ydotool", "click", "0x40"), ("ydotool", "click", "0x80")]

    asyncio.run(run())


def test_drive_open_reports_observed_class_to_freefall():
    async def run():
        client = await client_with([], drive=True)
        assert client.view
        target = inputs.Destination("Garden", address="0x12")
        with (
            patch.object(desktop, "execute_input", return_value=target),
            patch.object(inputs.Destination, "current", return_value=WINDOW["address"]),
            patch.object(desktop, "command", return_value="[]"),
            patch.object(client, "refresh", return_value=client.view),
            patch.object(client.session, "resolve") as resolve,
        ):
            await client.execute(dict(line='open "Window 0x12"', cmd_id="x", frame_seq=client.view.frame.seq))
        assert resolve.call_args.args[1]["observed"] == {"opened_app": "Garden"}

    asyncio.run(run())


def test_held_keys_and_drag_use_the_guarded_drive_path():
    pytest.importorskip("evdev")

    async def run():
        client = await client_with([], drive=True)
        assert client.view
        sent = []

        async def command(*args):
            sent.append(args)
            return '{"x":120,"y":120}' if args[-1] == "cursorpos" else ""

        brain = client.session.brain(model=FakeProvider())
        with (
            patch.object(inputs, "command", command),
            patch.object(inputs, "active_window", return_value=WINDOW),
            patch.object(client, "refresh", return_value=client.view),
        ):
            await brain.raw(["hold shift", "drag 10 10 100 90", "release shift"])
        assert [c for c in sent if c[0] == "ydotool"] == [
            ("ydotool", "key", "42:1"),
            ("ydotool", "click", "0x40"),
            ("ydotool", "click", "0x80"),
            ("ydotool", "key", "42:0"),
        ]
        assert any("x = 300, y = 280" in c[-1] for c in sent)
        assert not client.held.releases

    asyncio.run(run())


@pytest.mark.parametrize("confidence,verification", [(0.98, 0.98), (0.98, 0.4), (0.3, None)])
def test_voice_single_press_checks_result_and_never_repeats(confidence, verification):
    async def run():
        client = await client_with([button("Highlighter")])
        assert client.view
        client.record["transcript"] = "Click the highlighter"
        choice = client.view.table.lines()[0]
        provider = FakeProvider(script='say "Which tool?"')
        provider.name = "planner"
        service = AsyncMock()
        service.request.side_effect = [
            {
                "answers": {
                    "addressed_to_agent": {"type": "noul", "noul": 1},
                    "direct_press": {"type": "noul", "noul": 0.99},
                }
            },
            {
                "answers": {
                    "pick": {
                        "type": "choice",
                        "choice": choice,
                        "probabilities": {choice: confidence, "NONE": 1 - confidence},
                    }
                }
            },
            {"answers": {"step_done": {"type": "noul", "noul": verification}}},
        ]
        second = io.BytesIO()
        Image.new("RGB", (300, 200), "yellow").save(second, "JPEG")
        with (
            patch.object(desktop, "command", return_value="[]"),
            patch.object(screen, "active_window", side_effect=[WINDOW] * 2 + [dict(WINDOW, title="Marked")] * 2),
            patch.object(screen, "screenshot", side_effect=[image(), (second.getvalue(), (300, 200))]),
            patch.object(screen, "accessible", return_value=[button("Highlighter")]),
            patch.object(desktop, "execute_input") as post,
        ):
            answer = await desktop.assist(client.record, {}, provider, client.stop, print, "", service, False)
        if verification is None:
            post.assert_not_awaited()
            assert answer == "Which tool?"
        else:
            post.assert_awaited_once()
            assert not provider.calls
            evidence = service.request.await_args.args[0]["state"][0]
            assert "Scratch" in evidence and "Marked" in evidence
            assert client.record["verified_p"] == verification
            assert client.record["outcome"] == ("verified" if verification > 0.95 else "unverified")
            assert service.request.await_args.args[0]["state"][1]["type"] == "image_url"

    asyncio.run(run())


@pytest.mark.parametrize("changed", [False, True])
def test_only_share_a_pending_control_read_in_the_same_window(changed):
    async def run():
        new = dict(WINDOW, address="0x2") if changed else WINDOW
        read = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(read.set_result, (WINDOW, [button("First")]))
        with patch.object(screen, "accessible", return_value=[button("Fresh")]) as current:
            controls = await screen.current_controls(new, read)
            assert controls[0]["label"] == ("Fresh" if changed else "First")
            assert current.await_count == int(changed)
            # Once the read has completed, it cannot supply a subsequent frame.
            assert (await screen.current_controls(WINDOW, read))[0]["label"] == "Fresh"

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["drive", "background", "ax_only", "dismissed"])
def test_menu_press_rechecks_target_and_uses_one_drive_click(mode):
    async def run():
        item = dict(button("Week W"), role="menu item", actions=["select"])
        client = await client_with([item], drive=mode != "background")
        assert client.view
        request = dict(line="press #1", frame_seq=client.view.frame.seq, cmd_id="example", ax_only=mode == "ax_only")
        with (
            patch.object(inputs, "active_window", return_value=WINDOW),
            patch.object(inputs, "accessible", return_value=[] if mode == "dismissed" else [item]),
            patch.object(inputs, "command", return_value='{"x":190,"y":138}') as send,
            patch.object(inputs, "cua", return_value={"ok": True}) as cua,
            patch.object(client, "refresh", return_value=client.view),
        ):
            await client.execute(request)
        step = client.record["steps"][-1]
        if mode == "drive":
            cua.assert_not_awaited()
            assert step["posted"]
            assert "x = 190, y = 138" in send.await_args_list[0].args[-1]
            assert [c.args for c in send.await_args_list if c.args[0] == "ydotool"] == [
                ("ydotool", "click", "-r", "1", "0xC0")
            ]
        elif mode == "dismissed":
            send.assert_not_awaited()
            cua.assert_not_awaited()
            assert not step["posted"] and step["error"] == "stale_target"
        else:
            send.assert_not_awaited()
            cua.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("retry", [False, True])
def test_follow_up_context_only_goes_to_the_listening_question(retry):
    service = AsyncMock(spec=DecisionService)
    ignored = {"answers": {"addressed_to_agent": {"type": "noul", "noul": 0.01}}}
    if retry:
        service.request.side_effect = [RuntimeError(), ignored]
    else:
        ignored["answers"]["direct_press"] = {"type": "noul", "noul": 0.01}
        service.request.return_value = ignored
    record = dict(transcript="What about next week?", live=True, steps=[])
    previous = "Show me my week."
    asyncio.run(desktop.assist(record, {}, None, KillSwitch(), print, previous, service, True))
    assert record["outcome"] == "ignored"
    assert service.request.await_count == 1 + int(retry)
    for call in service.request.await_args_list:
        payload = call.args[0]
        assert payload["state"] == ["What about next week?"]
        for name, question in payload["questions"].items():
            assert (previous in question["instructions"]) == (name == "addressed_to_agent")


def test_cancelled_capture_drains_child_output_before_returning():
    async def run():
        child = AsyncMock(returncode=None)
        child.kill = lambda: None
        reading = asyncio.Event()
        drained = asyncio.Event()

        async def communicate(data=None):
            if reading.is_set():
                drained.set()
                return b"", None
            reading.set()
            await asyncio.Event().wait()

        child.communicate.side_effect = communicate
        with patch.object(asyncio, "create_subprocess_exec", return_value=child):
            capture = asyncio.create_task(omarchy.command_bytes("grim"))
            await reading.wait()
            capture.cancel()
            with pytest.raises(asyncio.CancelledError):
                await capture
            assert drained.is_set()

    asyncio.run(run())
