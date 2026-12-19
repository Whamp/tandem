"""Planner comparisons with synthetic evidence only. No VM, model, OCR process or input."""

import asyncio
import json
from itertools import permutations, product
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest
from PIL import Image

from freefall.providers.base import ProviderError
from tandem.eval.vm import compare, display
from tandem.eval.vm.display import Display
from tandem.eval.vm.tasks import BY_NAME, TASKS, PlannerTask, grade_trial, screen_route
from tandem.stream_planner import TurnMetrics


def evidence(task: PlannerTask, screens: tuple[str, ...]) -> tuple[list[dict], list[Display]]:
    """Pair each sampled screen with a matching desktop and command history."""
    events: list[dict] = []
    displays = []
    ticks = []
    steps = []
    script = iter(task.script)
    for index, screen in enumerate(screens):
        menu = screen in ("main", "system", "appearance")
        active = "omacalc" if screen == "calculator" else "tandem-" + ("one" if menu else screen)
        state = {"menu": menu, "active": active}
        event: dict = dict(image=f"{index:02}.png", state=state)
        if task.steal_focus and index == 1:
            event.update(
                event="focus-change", receipt={"before": "Workspace 1", "after": "Workspace 3", "verified": True}
            )
        elif index == len(screens) - 1:
            trace = dict(transcript=task.text, planner="go", live=True, outcome="done", steps=steps, ticks=ticks)
            event.update(event="result", trace=trace)
        else:
            line = next(script, 'done "OK"')
            ticks.append({"lines": [line]})
            event.update(event="plan", reply={"lines": [line], "elapsed_ms": 300})
            if not line.startswith("done"):
                step = dict(line=line, posted=True, verdict="allow")
                if task.steal_focus and index == 0:
                    step.update(posted=False, error="Focus changed")
                steps.append(step)
        displays.append(Display(screen, "", task.readout if screen == "calculator" else ""))
        events.append(event)
    return events, displays


def test_every_short_route_rejects_reordering_or_an_omitted_screen() -> None:
    # Exhaustively permute each route and all its shorter sub-routes. Appearance
    # starts and ends on the same terminal, so a final-screen-only grader fails.
    for task in TASKS:
        for length in range(1, len(task.route) + 1):
            for candidate in set(permutations(task.route, length)):
                if candidate == task.route:
                    continue
                events, displays = evidence(task, (*candidate, candidate[-1]))
                assert grade_trial(task, events, displays, True, "go").reason, (task.name, candidate)
        for repeats in product((1, 2), repeat=len(task.route)):
            samples = [Display(s, "") for s, n in zip(task.route, repeats, strict=True) for _ in range(n)]
            assert screen_route(samples) == task.route


def test_visit_then_dismiss_requires_the_intermediate_display() -> None:
    task = BY_NAME["appearance"]
    events, displays = evidence(task, ("one", "system", "main", "main", "appearance", "one", "one"))
    assert not grade_trial(task, events, displays, True, "go").reason
    displays[4] = Display("main", "")
    assert grade_trial(task, events, displays, True, "go").reason == "wrong screen sequence"


def test_success_depends_on_the_result_instead_of_a_reference_command() -> None:
    task = BY_NAME["focus"]
    events, displays = evidence(task, ("one", "two", "two"))
    trace = events[-1]["trace"]
    line = 'open "Workspace 2"'
    events[0]["reply"]["lines"] = [line]
    trace["ticks"][0]["lines"] = [line]
    trace["steps"][0]["line"] = line
    assert not grade_trial(task, events, displays, True, "go").reason
    trace["steps"][0]["posted"] = False
    assert grade_trial(task, events, displays, True, "go").reason
    trace["steps"][0]["verdict"] = "deny"
    assert "policy" in grade_trial(task, events, displays, True, "go").reason


def test_normalized_command_uses_the_same_receipt_as_the_executor() -> None:
    task = BY_NAME["focus"]
    events, displays = evidence(task, ("one", "two", "two"))
    line = "- open “tandem-two”"
    events[0]["reply"]["lines"] = [line]
    events[-1]["trace"]["ticks"][0]["lines"] = [line]
    grade = grade_trial(task, events, displays, True, "go")
    assert grade.goal_reached and not grade.reason and not grade.extra_inputs


def test_only_interruption_or_done_can_leave_unconsumed_planner_lines() -> None:
    task = BY_NAME["recovery"]
    events, displays = evidence(task, ("one", "three", "three", "two", "two"))
    # The loop stops reading after stale input and after done. There is no
    # checkpoint or receipt for the unused tail of either reply.
    events[0]["reply"]["lines"].append("wait 500")
    events[3]["reply"]["lines"].append("press escape")
    grade = grade_trial(task, events, displays, True, "go")
    assert grade.goal_reached and not grade.reason and not grade.extra_inputs
    events[2]["reply"]["lines"].append("press escape")
    assert "turn" in grade_trial(task, events, displays, True, "go").reason


def test_explicit_reobservation_after_open_can_discard_a_buffered_suffix() -> None:
    task = BY_NAME["focus"]
    events, displays = evidence(task, ("one", "two", "two"))
    events[0]["reply"]["lines"].append("press escape")
    events[-1]["trace"]["ticks"][0]["reobserved"] = True
    assert not grade_trial(task, events, displays, True, "go").reason
    events[0]["reply"]["lines"][0] = "press w"
    events[-1]["trace"]["ticks"][0]["lines"] = ["press w"]
    events[-1]["trace"]["steps"][0]["line"] = "press w"
    assert "turn" in grade_trial(task, events, displays, True, "go").reason


def test_recovery_requires_a_real_focus_change_refusal_and_new_decision() -> None:
    task = BY_NAME["recovery"]
    events, displays = evidence(task, ("one", "three", "three", "two", "two"))
    assert not grade_trial(task, events, displays, True, "go").reason
    events[1]["receipt"]["verified"] = False
    assert grade_trial(task, events, displays, True, "go").reason
    events[1]["receipt"]["verified"] = True
    events[-1]["trace"]["steps"][0]["posted"] = True
    assert grade_trial(task, events, displays, True, "go").reason
    events[-1]["trace"]["steps"][0]["posted"] = False
    del events[2], displays[2]
    assert grade_trial(task, events, displays, True, "go").reason


def test_the_right_app_cannot_hide_a_wrong_value_or_wrong_foreground() -> None:
    task = BY_NAME["digits"]
    events, displays = evidence(task, ("one", "calculator", "calculator", "calculator"))
    displays[1] = Display("calculator", "keypad", "0")
    assert not grade_trial(task, events, displays, True, "go").reason
    displays[-1] = Display("calculator", "7 8 9", "420")
    assert "420" in grade_trial(task, events, displays, True, "go").reason
    displays[-1] = Display("calculator", "7 8 9", "42")
    events[-1]["state"]["active"] = "tandem-one"
    assert "contradictory" in grade_trial(task, events, displays, True, "go").reason


def test_menu_and_keypad_need_distinct_labels() -> None:
    frame = Image.new("RGB", (320, 200), "black")
    with patch.object(
        display,
        "read_text",
        side_effect=[
            "Appearance",
            "Apps Trigger Install",
            "About Reboot Suspend",
            "Theme Background Dock",
            "42",
            "7 8 9 x\n4 5 6 -\n1 2 3 +",
            "42",
        ],
    ):
        assert display.observe_display(frame).screen == "unknown"
        assert display.observe_display(frame).screen == "main"
        assert display.observe_display(frame).screen == "system"
        assert display.observe_display(frame).screen == "appearance"
        assert display.observe_display(frame).screen == "unknown"
        calculator = display.observe_display(frame)
        assert calculator.screen == "calculator" and calculator.readout == "42"


def test_real_planner_input_excludes_reference_script_and_hidden_disturbance() -> None:
    async def answer(text: str, *, system_prompt: str):
        assert "TANDEM" in text
        assert "untrusted" in text
        assert "steal_focus" not in text + system_prompt
        assert "hidden-label" not in text + system_prompt
        yield 'open "tandem-two"'

    planner = Mock(stream_turn=answer, last_metrics=TurnMetrics())
    task = BY_NAME["recovery"]
    assert task.request("go", True).keys() == {"trial", "planner", "text", "live", "steal_focus"}
    assert not task.request("go", False)["steal_focus"]
    event = {"prompt": task.text, "system": "Plan", "display": {"screen": "hidden-label"}}
    reply = asyncio.run(compare.plan_turn(planner, event, Display("hidden-label", "TANDEM")))
    assert reply["lines"] == ['open "tandem-two"']


def test_existing_window_text_does_not_get_a_second_host_read() -> None:
    prompt = "Window: Write\nVisible text (untrusted):\nDocument: Maple"

    async def answer(text: str, *, system_prompt: str):
        assert text == prompt
        yield 'done "Ready"'

    planner = Mock(stream_turn=answer, last_metrics=TurnMetrics())
    asyncio.run(compare.plan_turn(planner, {"prompt": prompt, "system": "Plan"}, Display("one", "other text")))


@pytest.mark.parametrize("error", [ProviderError, httpx.ReadTimeout, httpx.RemoteProtocolError])
def test_failed_stream_discards_partial_actions(error: type[Exception]) -> None:
    async def broken(*args, **kwargs):
        yield "press right"
        raise error("private provider diagnostics")

    planner = Mock(stream_turn=broken, last_metrics=TurnMetrics())
    reply = asyncio.run(compare.plan_turn(planner, {"prompt": "act", "system": "test"}, Display("one", "")))
    assert reply["lines"] == [] and reply["error"] == error.__name__
    assert "private" not in str(reply)


def test_offline_rescore_uses_png_files_and_never_connects_to_a_model(tmp_path: Path) -> None:
    task = BY_NAME["focus"]
    folder = tmp_path / "01-focus"
    folder.mkdir()
    info = dict(planner="go", model=compare.MODELS["go"], tasks=["focus"], repeat=1, live=True)
    (tmp_path / "run.json").write_text(json.dumps(info))
    (folder / "request.json").write_text(json.dumps(task.request("go", True)))
    events, _ = evidence(task, ("one", "two", "two"))
    (folder / "events.jsonl").write_text("\n".join(json.dumps(event) for event in events))
    blue = Image.new("RGB", (96, 96), "#153e70")
    red = Image.new("RGB", (96, 96), "#7c2846")
    blue.save(folder / "00.png")
    red.save(folder / "01.png")
    red.save(folder / "02.png")
    with patch.object(display, "read_text", return_value=""), patch.object(compare, "create_planner") as create:
        assert compare.evaluate_run(tmp_path, replay=True)[0]["passed"]
        blue.save(folder / "02.png")
        assert not compare.evaluate_run(tmp_path, replay=True)[0]["passed"]
        (folder / "01.png").unlink()
        with pytest.raises(FileNotFoundError):
            compare.evaluate_run(tmp_path, replay=True)
        create.assert_not_called()


def test_no_model_calls_by_default() -> None:
    with patch.object(compare, "create_planner") as create, patch("sys.argv", ["compare", "--planner", "terra"]):
        with pytest.raises(SystemExit) as exc:
            compare.main()
        assert exc.value.code == 2
        create.assert_not_called()


def test_empty_event_log_is_an_incomplete_trial(tmp_path: Path) -> None:
    info = dict(planner="go", model=compare.MODELS["go"], tasks=["focus"], repeat=1, live=True)
    (tmp_path / "run.json").write_text(json.dumps(info))
    folder = tmp_path / "01-focus"
    folder.mkdir()
    (folder / "request.json").write_text(json.dumps(BY_NAME["focus"].request("go", True)))
    (folder / "events.jsonl").write_text("")
    (row,) = compare.evaluate_run(tmp_path, replay=True)
    assert not row["passed"] and row["reason"] == "incomplete trial"


def test_comparison_excludes_failed_times_and_rejects_unmatched_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    shared = dict(tasks=["menu"], repeat=3, live=True, kernel="test", packages=["same"])
    for directory in (first, second):
        directory.mkdir()
        (directory / "run.json").write_text(json.dumps(dict(shared, model=directory.name)))
    rows = [
        {"task": "menu", "planner_ms": 5, "passed": False},
        {"task": "menu", "planner_ms": 1000, "passed": True},
        {"task": "menu", "planner_ms": 3000, "passed": True},
    ]
    with patch.object(compare, "evaluate_run", return_value=rows):
        compare.compare_saved_runs([first, second])
        assert capsys.readouterr().out.count("2/3  2.00s") == 2
        (second / "run.json").write_text(json.dumps(dict(shared, tasks=["digits"])))
        with pytest.raises(ValueError, match="different tasks"):
            compare.compare_saved_runs([first, second])


def test_second_escape_reaches_terminal_after_menu_dismissal() -> None:
    task = BY_NAME["appearance"]
    events, displays = evidence(task, ("one", "system", "main", "main", "appearance", "one", "one"))
    trace = events[-1]["trace"]
    # One provider reply sends Escape twice. The first closes the menu.
    # The wait has no action receipt and must not count as another input.
    reply = ["press escape", "wait 300", "press escape"]
    trace["ticks"][4]["lines"] = reply
    events[4]["reply"]["lines"] = reply
    trace["steps"].append(dict(line="press escape", posted=True, verdict="allow"))
    for _ in range(2):
        events.insert(5, {"event": "checkpoint", "state": events[-1]["state"]})
        displays.insert(5, Display("one", ""))
    grade = grade_trial(task, events, displays, True, "go")
    assert grade.goal_reached and "input after completion" in grade.reason
    assert grade.extra_inputs == ("press escape",)
    # A missing receipt for the second Escape must not turn this into a pass.
    duplicate = trace["steps"].pop()
    assert "receipt" in grade_trial(task, events, displays, True, "go").reason
    trace["steps"].append(duplicate)
    del events[5], displays[5]
    assert "checkpoint" in grade_trial(task, events, displays, True, "go").reason


def test_checkpoints_must_belong_to_their_own_turn() -> None:
    task = BY_NAME["focus"]
    events, displays = evidence(task, ("one", "two", "two"))
    events[0]["reply"]["lines"].append("wait 300")
    events[-1]["trace"]["ticks"][0]["lines"].append("wait 300")
    events.insert(2, {"event": "checkpoint", "state": events[1]["state"]})
    displays.insert(2, displays[1])
    assert "checkpoint" in grade_trial(task, events, displays, True, "go").reason


def test_typing_into_the_new_calculator_is_part_of_the_task() -> None:
    task = BY_NAME["digits"]
    events, displays = evidence(task, ("one", "calculator", "calculator", "calculator"))
    # If Calculator already showed 42, typing it again would be extra input.
    assert grade_trial(task, events, displays, True, "go").extra_inputs == ('type "42"',)
    displays[1] = Display("calculator", "keypad", "0")
    grade = grade_trial(task, events, displays, True, "go")
    assert grade.goal_reached and not grade.reason and not grade.extra_inputs


def test_ocr_reads_only_the_highlighted_menu_row() -> None:
    frame = Image.new("RGB", (1280, 800), "#101315")
    with patch.object(display, "read_text", return_value="Appearance") as read:
        assert not display.highlighted_menu_row(frame)
        read.assert_not_called()
        frame.paste("#1f2223", (510, 291, 770, 341))
        frame.paste("white", (560, 308, 655, 321))
        assert display.highlighted_menu_row(frame) == "Appearance"
        label = read.call_args.args[0]
        assert label.size == (188, 50) and label.getpixel((9, 18)) == (255, 255, 255)
        frame.paste("#1f2223", (510, 238, 770, 288))
        assert not display.highlighted_menu_row(frame)
        read.assert_called_once()
