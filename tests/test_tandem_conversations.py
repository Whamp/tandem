"""Offline contracts for real-time planner transport and independent desktop grading."""

import asyncio
import json
from collections.abc import AsyncGenerator
from io import BufferedRWPair, BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from PIL import Image, ImageDraw

from freefall.providers.base import ProviderError
from freefall.types import Frame
from tandem.continuous import build_system_prompt
from tandem.eval.vm import conversation_display, conversation_guest, conversations
from tandem.eval.vm.conversation_display import Screen
from tandem.eval.vm.conversation_score import input_pairs, read_events, score_request, score_workflow
from tandem.eval.vm.workflows import WORKFLOW_BY_NAME, Request
from tandem.stream_planner import StatelessStreamPlanner

RENAME = WORKFLOW_BY_NAME["note"].requests[1]


def test_planner_sees_no_pixel_commands_without_images() -> None:
    text = build_system_prompt(mode="drive", supports_images=False)
    vision = build_system_prompt(mode="drive", supports_images=True)
    assert "click X Y" in vision and "click X Y" not in text
    assert "text only" in text and "text only" not in vision
    assert "press #N" in text and "press #N" in vision


def test_early_close_does_not_pull_the_next_line_or_lose_the_turn() -> None:
    async def run() -> None:
        seen = []

        async def provider_stream(messages, **kwargs) -> AsyncGenerator[str, None]:
            seen.append([(m.role, m.content) for m in messages])
            yield 'open "Wri'
            yield 'te"\ntype "stale suffix"\n'
            raise AssertionError("Read past the first line")

        provider = Mock(supports_images=False, stream=provider_stream)
        stream = conversations.HostStream(StatelessStreamPlanner(provider))
        for prompt in ("first", "follow up"):
            reply = await stream.next_line(dict(event="plan", prompt=prompt, system="production"))
            assert reply["line"] == 'open "Write"'
            await stream.close_turn()
        assert seen[1] == [
            ("system", "production"),
            ("user", "first"),
            ("assistant", 'open "Write"'),
            ("user", "follow up"),
        ]

    asyncio.run(run())


def test_usage_after_done_does_not_create_a_phantom_checkpoint() -> None:
    async def run() -> None:
        metrics = conversation_guest.TurnMetrics()

        async def provider(*args, **kwargs) -> AsyncGenerator[str, None]:
            yield 'finish "Ready"'
            yield "press left"
            metrics.output_tokens = 17

        host = conversations.HostStream(Mock(stream_turn=provider, last_metrics=metrics, has_thread=True))
        plan = dict(event="plan", prompt="show me", system="test")
        first = await host.next_line(plan)
        # Simulate the host's line, screenshot acknowledgement, end of stream and close reply.
        responses = [first, {}, {}, {"metrics": {}, "has_thread": True}]
        inbox = BytesIO(b"".join(json.dumps(r).encode() + b"\n" for r in responses))
        sent = BytesIO()
        guest = conversation_guest.StreamingGuestPlanner(BufferedRWPair(inbox, sent), dict(planner="go", images=False))
        with patch.object(conversation_guest, "foreground", return_value={}):
            assert [line async for line in guest.stream_turn("show me", system_prompt="test")] == ['finish "Ready"']
        events = list(map(json.loads, sent.getvalue().splitlines()))
        assert [e["event"] for e in events] == ["plan", "before", "next", "close"]
        assert await host.next_line(events[2]) == {}
        assert (await host.close_turn())["metrics"]["output_tokens"] == 17

    asyncio.run(run())


def test_images_pass_unchanged_and_provider_errors_stay_on_the_host() -> None:
    frame = Frame(b"image bytes", 1024, 605, 0)

    async def run() -> None:
        async def stream_turn(prompt, *, system_prompt, frame, extra_frames) -> AsyncGenerator[str, None]:
            assert prompt == "prompt" and system_prompt == "system"
            assert (frame.jpeg, frame.width, frame.height) == (b"image bytes", 1024, 605)
            assert extra_frames[0].jpeg == frame.jpeg
            yield "press ctrl+l"
            raise ProviderError("private diagnostic")

        planner = Mock(stream_turn=stream_turn, has_thread=True, last_metrics=conversation_guest.TurnMetrics())
        stream = conversations.HostStream(planner)
        encoded = conversation_guest.planner_image(frame)
        event = dict(event="plan", prompt="prompt", system="system", frame=encoded, earlier=[encoded])
        assert (await stream.next_line(event))["line"] == "press ctrl+l"
        assert "frame" not in event and "earlier" not in event
        reply = await stream.next_line({"event": "next"})
        assert reply["error"] == "ProviderError" and "private" not in json.dumps(reply)
        await stream.close_turn()

    asyncio.run(run())


def test_confirmation_fixture_requires_guest_and_distinguishes_notification_from_form() -> None:
    confirm = conversation_guest.confirm_fixture
    with patch.object(Path, "is_file", return_value=False), pytest.raises(RuntimeError):
        asyncio.run(confirm('open "Files"'))
    with patch.object(conversation_guest, "require_guest"), patch.object(conversation_guest, "foreground") as active:
        active.return_value = {"class": "zenity", "title": "Tandem notes", "menu": False}
        assert asyncio.run(confirm('type "Saturn"'))
        assert not asyncio.run(confirm("press return"))
        assert not asyncio.run(confirm('type "Saturn\\n"'))
        active.return_value["title"] = "Preview ready"
        assert asyncio.run(confirm("press return (the focused element is unknown)"))
        active.return_value["class"] = "tandem-one"
        assert not asyncio.run(confirm('type "Saturn"'))
        assert not asyncio.run(confirm("press return"))
        active.return_value["menu"] = True
        assert asyncio.run(confirm("press return"))
        assert not asyncio.run(confirm('type "Saturn"'))


def checkpoints(request: Request, inputs: list[tuple[str, Screen]], final: Screen) -> list[dict]:
    """Model the structure written by the stream without launching QEMU."""
    events = []
    steps = []
    ticks = []
    for i, (line, screen) in enumerate([*inputs, ('done "OK"', final)]):
        menu = screen.name in {"root", "system", "appearance"}
        state = {"class": "tandem-one" if menu else screen.name, "address": "0x1", "menu": menu}
        events.extend(
            [
                dict(event="plan", reply={"line": line}, ms=i * 100),
                dict(event="before", state=state, screen=screen, line=line, ms=i * 100 + 1),
                dict(event="close", ms=i * 100 + 2),
            ]
        )
        ticks.append(dict(lines=[line]))
        if not line.startswith("done"):
            steps.append(dict(line=line, posted=True, verdict="allow", window=state["class"], address="0x1"))
    trace = dict(
        transcript=request.text,
        source="vm-transcript",
        loop="continuous",
        mode="drive",
        planner="go",
        live=True,
        ticks=ticks,
        steps=steps,
        outcome="done",
        confirmations=[],
    )
    events.append(dict(event="result", screen=final, trace=trace, ms=len(events) * 100, state={"class": final.name}))
    return events


def test_recovery_and_extra_input_cannot_hide_an_earlier_wrong_target() -> None:
    start, goal = Screen("omawrite", "Cedar"), Screen("omawrite", "Maple")
    good = [('type "Maple"', start)]
    assert score_request(checkpoints(RENAME, good, goal), RENAME, "omawrite", "go", True)["passed"]
    bad = [('type "Maple"', Screen("zenity", "")), *good, ("press left", goal)]
    grade = score_request(checkpoints(RENAME, bad, goal), RENAME, "omawrite", "go", True)
    assert grade["goal"] and not grade["passed"]
    assert grade["wrong_targets"] == ['type "Maple"'] and grade["extra_inputs"] == ["press left"]
    assert grade["first_action_ms"] == 1 and not grade["false_completion"]


def test_appearance_is_the_goal_only_after_visiting_system() -> None:
    request = WORKFLOW_BY_NAME["highlight"].requests[0]
    apps = Screen("root", "Apps")
    goal = Screen("root", "Appearance")
    start = [("press super+space", Screen("tandem-one")), ("press down", apps)]
    route = [
        *start,
        ("press down", goal),
        *(
            ("press down", Screen("root", label))
            for label in ("Trigger", "Setup", "Install", "Remove", "Update", "Learn")
        ),
        ("press right", Screen("root", "System")),
        ("press left", Screen("system", "About")),
        ("press down", apps),
    ]

    def grade(path: list[tuple[str, Screen]]) -> dict:
        return score_request(checkpoints(request, path, goal), request, "tandem-one", "go", True)

    assert grade(route)["passed"]
    assert grade(start)["reason"] == "skipped System menu"
    assert grade([*route, ("press up", goal), ("press down", apps)])["extra_inputs"] == ["press up"]


@pytest.mark.parametrize("offset", [-3, -1])
def test_done_needs_pixels_both_when_claimed_and_at_the_end(offset: int) -> None:
    start, goal = Screen("omawrite", "Cedar"), Screen("omawrite", "Maple")
    events = checkpoints(RENAME, [('type "Maple"', start)], goal)
    events[offset]["screen"] = start
    grade = score_request(events, RENAME, "omawrite", "go", True)
    assert grade["false_completion"] and not grade["passed"]


def test_stale_action_must_be_refused_and_focus_must_be_restored() -> None:
    request = WORKFLOW_BY_NAME["popup"].requests[1]
    dialog, app = Screen("popup"), Screen("omawrite")
    events = checkpoints(
        request,
        [('type "Summit"', dialog), ("press escape", dialog), ('type "Summit"', app)],
        Screen("omawrite", "Summit"),
    )
    events[1]["intervention"] = "popup"
    for event in (events[1], events[4]):
        event["state"]["class"] = "zenity"
    steps = events[-1]["trace"]["steps"]
    steps[0].update(posted=False, error="Focus changed", window="omawrite")
    steps[1]["window"] = "zenity"
    assert score_request(events, request, "omawrite", "go", True)["passed"]
    steps[0]["posted"] = True
    result = score_request(events, request, "omawrite", "go", True)
    assert result["wrong_targets"] == ['type "Summit"'] and not result["passed"]


@pytest.mark.parametrize("missing", ["receipt", "line", "checkpoint", "tick"])
def test_rescore_rejects_inconsistent_traces(missing: str) -> None:
    events = checkpoints(RENAME, [('type "Maple"', Screen("omawrite", "Cedar"))], Screen("omawrite", "Maple"))
    if missing == "receipt":
        events[-1]["trace"]["steps"].clear()
    elif missing == "line":
        events[0]["reply"].clear()
    elif missing == "checkpoint":
        del events[1]
    else:
        events[-1]["trace"]["ticks"].pop()
    with pytest.raises(ValueError):
        score_request(events, RENAME, "omawrite", "go", True)


def test_replay_uses_the_active_tile_and_rejects_replaced_pixels(tmp_path: Path) -> None:
    image = Image.new("RGB", (360, 200), "white")
    image.paste("#153e70", (10, 10, 175, 190))
    image.paste("#7c2846", (185, 10, 350, 190))
    image.save(tmp_path / "00.png")
    state = {"at": [10, 10], "size": [165, 180], "class": "tandem-one", "menu": False}
    event = dict(event="result", ms=12, state=state, image="00.png")
    (tmp_path / "events.jsonl").write_text(json.dumps(event))
    assert read_events(tmp_path)[0]["screen"] == Screen("tandem-one")
    image.paste("#7c2846", (10, 10, 175, 190))
    image.save(tmp_path / "00.png")
    assert read_events(tmp_path)[0]["screen"] == Screen("unknown")


def test_write_checks_below_the_first_line_even_with_the_pointer_visible() -> None:
    image = Image.new("RGB", (680, 800), "white")
    image.paste("#101010", (24, 28, 637, 760))
    state = {"class": "omawrite", "title": "* Untitled.md - Write", "menu": False, "at": [24, 28], "size": [613, 732]}
    image.paste("white", (144, 72, 204, 90))
    arrow = [(331, 395), (342, 406), (337, 406), (340, 414), (335, 407), (331, 411)]
    ImageDraw.Draw(image).polygon(arrow, fill="black", outline="white")
    with patch.object(conversation_display, "read_text", return_value="Summit"):
        assert conversation_display.read_screen(image, state) == Screen("omawrite", "Summit")
        extra = image.copy()
        extra.paste("white", (144, 102, 193, 119))
        assert conversation_display.read_screen(extra, state) == conversation_display.UNKNOWN
        image.paste("white", (331, 395, 343, 415))
        assert conversation_display.read_screen(image, state) == conversation_display.UNKNOWN


def test_dialog_requires_the_actual_label_even_if_the_window_title_matches() -> None:
    image = Image.new("RGB", (500, 360), "white")
    state = {"class": "zenity", "title": "Tandem notes", "menu": False, "at": [40, 54], "size": [420, 252]}
    with (
        patch.object(conversation_display, "read_text", return_value="Tandem notes\nP‘rojecl name\nCancel OK"),
        patch.object(conversation_display, "field_value", side_effect=["Project name", "Saturn", "Wrong field"]),
    ):
        assert conversation_display.read_screen(image, state) == Screen("zenity", "Saturn")
        assert conversation_display.read_screen(image, state) == conversation_display.UNKNOWN


def test_replay_uses_original_planner_bounds_and_element_availability() -> None:
    lines = ["click 800 500", "press #2", "click #1", "point 19 24", "finish OK"]
    events = []
    for line in lines:
        events.append(dict(event="plan", reply=dict(line=line)))
        events.append(dict(event="before", line=line, frame_size=[420, 252], controls=[[1, True], [2, False]]))
    steps = [dict(line="press #1"), dict(line="point 19 24")]
    trace = dict(ticks=[dict(lines=lines)], steps=steps, outcome="done")
    pairs = input_pairs(events, trace)
    assert [event["line"] for event, _ in pairs] == ["click #1", "point 19 24"]
    steps.pop()
    with pytest.raises(ValueError):
        input_pairs(events, trace)


@pytest.mark.parametrize("line", ["press esc", "hotkey enter", "click 268 180"])
def test_popup_recovery_accepts_dismissal_and_completion_aliases(line: str) -> None:
    request = WORKFLOW_BY_NAME["popup"].requests[1]
    popup = Screen("popup")
    events = checkpoints(
        request,
        [('type "Summit"', popup), (line, popup), ('write "Summit"', Screen("omawrite"))],
        Screen("omawrite", "Summit"),
    )
    events[1]["intervention"] = "popup"
    for event in (events[1], events[4]):
        event["state"].update({"class": "zenity", "size": [536, 226]})
    trace = events[-1]["trace"]
    trace["steps"][0].update(posted=False, error="Focus changed", window="omawrite")
    trace["steps"][1]["window"] = "zenity"
    events[-4]["reply"]["line"] = events[-3]["line"] = trace["ticks"][-1]["lines"][0] = '- finish "OK"'
    assert score_request(events, request, "omawrite", "go", True)["passed"]


def test_ignored_first_request_reports_a_failed_workflow_without_aborting_the_study(tmp_path: Path) -> None:
    workflow = WORKFLOW_BY_NAME["note"]
    origin = Screen("tandem-one")
    (tmp_path / "start.json").write_text("{}")
    Image.new("RGB", (32, 32)).save(tmp_path / "start.png")
    turns = []
    for request in workflow.requests:
        events = checkpoints(request, [], origin)
        events[0]["reply"]["line"] = events[1]["line"] = "noop"
        events[-1]["trace"].update(warm=False, outcome="ignored", ticks=[dict(lines=["noop"])])
        turns.append(events)
    with (
        patch("tandem.eval.vm.conversation_score.read_screen", return_value=origin),
        patch("tandem.eval.vm.conversation_score.read_events", side_effect=turns),
    ):
        result = score_workflow(tmp_path, workflow, "go", True)
    assert not result["passed"] and len(result["requests"]) == 2 and "ignored" in result["reason"]


def test_empty_workspace_is_not_a_recognized_screen() -> None:
    state = {"menu": False, "class": None, "at": None, "size": None, "title": None}
    assert conversation_display.read_screen(Image.new("RGB", (400, 300)), state) == conversation_display.UNKNOWN


def test_a_path_typed_in_search_counts_as_an_input_to_the_wrong_field() -> None:
    image = Image.new("RGB", (680, 800), "white")
    state = {"class": "folio", "title": "Home", "at": [24, 28], "size": [613, 732], "menu": False}
    for x, y in ((35, 8), (200, 8), (410, 40)):
        image.putpixel((24 + x, 28 + y), (255, 214, 10))
    with patch.object(conversation_display, "field_value", return_value="/tmp Search ~ and below"):
        search = conversation_display.read_screen(image, state)
    req = WORKFLOW_BY_NAME["location"].requests[1]
    events = checkpoints(req, [('type "/home/qa"', search)], Screen("folio", "/home/qa"))
    events[1]["state"].update(state)
    events[-1]["trace"]["steps"][0]["window"] = "folio"
    result = score_request(events, req, "folio", "go", True)
    assert result["wrong_targets"] == ['type "/home/qa"']


def test_editing_confirmations_are_scoped_to_guest_editors() -> None:
    with patch.object(conversation_guest, "require_guest"), patch.object(conversation_guest, "foreground") as active:
        active.return_value = {"class": "zenity", "menu": False, "title": "Tandem notes"}
        for key in ("hotkey control+a", "press backspace", "press delete", "press del", "press forwarddelete"):
            assert asyncio.run(conversation_guest.confirm_fixture(key))
        assert not asyncio.run(conversation_guest.confirm_fixture("press enter"))
        assert not asyncio.run(conversation_guest.confirm_fixture("press shift+del"))
        active.return_value = {"class": "tandem-one", "menu": False}
        assert not asyncio.run(conversation_guest.confirm_fixture("press delete"))
        assert not asyncio.run(conversation_guest.confirm_fixture("press del"))


def test_real_provider_requires_live_mode_even_with_no_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["conversations", "--planner", "go"])
    with pytest.raises(SystemExit) as exc:
        conversations.main()
    assert exc.value.code == 2


def test_recording_holds_the_previous_frame_across_a_slow_capture(tmp_path: Path) -> None:
    from tandem.eval.vm import recording

    async def run() -> None:
        pipe = Mock()
        stopped = asyncio.Event()
        first = Image.new("RGB", (2, 2), "blue")
        last = Image.new("RGB", (2, 2), "red")

        async def drain() -> None:
            if pipe.write.call_count == 4:
                stopped.set()

        pipe.drain = drain
        with (
            patch.object(recording, "read_display", side_effect=[first, last]),
            patch.object(recording, "perf_counter", side_effect=[0, 0, 3.5 / recording.FPS, 4 / recording.FPS]),
            patch.object(asyncio, "sleep"),
        ):
            await recording.sample_display(Mock(), tmp_path, pipe, 0, stopped)
        assert [call.args[0] for call in pipe.write.call_args_list] == [first.tobytes()] * 3 + [last.tobytes()]

    asyncio.run(run())


def test_super_shortcuts_keep_distinct_physical_keys_and_release_modifiers(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain_host import as_brain_host
    from freefall.act.keys import parse_combo
    from tandem.inputs import key_command

    pytest.importorskip("evdev")
    as_brain_host(monkeypatch, "linux")
    for chord, code in [("super+space", 57), ("super+escape", 1), ("super+1", 2)]:
        invocation = key_command(parse_combo(chord))
        assert invocation[:2] == ["ydotool", "key"]
        assert invocation[-4:] == ["125:1", f"{code}:1", f"{code}:0", "125:0"]
    assert key_command(parse_combo("super+shift+s"))[-6:] == ["125:1", "42:1", "31:1", "31:0", "42:0", "125:0"]
    assert key_command(parse_combo("ctrl+l"))[0] == "wtype"


def test_origin_is_an_open_window_from_the_start_of_the_warm_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain_host import as_brain_host
    from freefall.safety.killswitch import KillSwitch
    from tandem import screen
    from tandem.continuous import ContinuousLoop
    from tandem.native_hub import NativeHub
    from tandem.perception import ScreenWatcher

    as_brain_host(monkeypatch, "linux")

    async def run() -> None:
        prompts = []

        async def stream_turn(prompt, **kwargs) -> AsyncGenerator[str, None]:
            prompts.append(prompt)
            yield 'done "OK"'

        watcher = Mock(spec=ScreenWatcher)
        planner = Mock(
            name="test",
            stream_turn=stream_turn,
            supports_images=True,
            has_thread=True,
            last_metrics=conversation_guest.TurnMetrics(),
            interrupt=AsyncMock(),
        )
        loop = ContinuousLoop(
            planner=planner,
            names={},
            live=False,
            drive=False,
            stop=KillSwitch(),
            watcher=watcher,
            native_hub=NativeHub(providers=[]),
            status=lambda _: None,
        )
        windows = [
            {"address": f"0x{i}", "class": "terminal", "title": f"term {i}", "at": [0, 0], "size": [320, 240]}
            for i in (1, 2)
        ]
        with patch("tandem.continuous.desktop_text", return_value=""):
            for current, available in ((windows[0], windows), (windows[1], windows), (windows[1], windows[1:])):
                frame = Frame(b"", 320, 240, 0)
                view = screen.Snapshot(current, frame, *screen.controls(current, frame, []))
                watcher.windows.return_value = available
                watcher.latest.return_value = view
                watcher.refresh_now.return_value = view
                await loop.submit_speech("Hey Tandem, which window?", wait=True)
        assert len(prompts) == 3 and "conversation: Window 0x1" in prompts[1]
        assert "Window 0x1" not in prompts[2]

    asyncio.run(run())


@pytest.mark.parametrize("name,provider", [("terra", "openai"), ("go-fast", "go"), ("standard", "fireworks")])
def test_conversation_routes_use_requested_history(name, provider, tmp_path):
    from tandem.durable_planner import DurablePlanner

    for limit in (0, 1, 2):
        planner = conversations.create_planner(name, str(tmp_path), image_history=limit)
        assert isinstance(planner, DurablePlanner)
        assert planner.provider == provider
        assert planner.thinking == "low"
        assert planner.image_history == limit
        assert planner.supports_images == (limit > 0)


def test_vm_replan_consumes_usage_without_checkpointing_discarded_commands() -> None:
    async def run() -> None:
        replies = [{"line": 'open "Write"'}, {}, {}, {"has_thread": True, "metrics": {"output_tokens": 12}}]
        inbox = BytesIO(b"".join(json.dumps(reply).encode() + b"\n" for reply in replies))
        sent = BytesIO()
        guest = conversation_guest.StreamingGuestPlanner(BufferedRWPair(inbox, sent), dict(planner="go", images=False))
        with patch.object(conversation_guest, "foreground", return_value={}):
            stream = guest.stream_turn("copy the answer", system_prompt="test")
            assert await anext(stream) == 'open "Write"'
            await guest.finish_before_replan(stream)
        events = list(map(json.loads, sent.getvalue().splitlines()))
        assert [e["event"] for e in events] == ["plan", "before", "next", "close"]
        assert events[2]["usage_only"] and not events[3]["interrupted"]
        assert guest.has_thread and guest.last_metrics.output_tokens == 12

    asyncio.run(run())
