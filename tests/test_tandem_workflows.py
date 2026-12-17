"""Offline checks for stateful execution, separate from scoring task success."""

import json
from unittest.mock import Mock, call

import pytest

from tandem.eval.desktop import DATA
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.eval.state import WORKFLOWS
from tandem.eval.workflows import run_workflow, workflow_prompt, workflow_verified


def recorded_runs():
    return list(map(json.loads, (DATA / "workflow-runs.jsonl").read_text().splitlines()))


def test_prompt_does_not_reveal_the_calendar_route():
    prompt = workflow_prompt("year-back", {"day": "2027-01-02"})
    assert "2027-01-02" in prompt and "2027-01-01" not in prompt


@pytest.mark.parametrize("model", [DEEPSEEK, TERRA])
def test_live_evidence_includes_every_attempt_and_fault(model):
    runs = [row for row in recorded_runs() if row["model"] == model]
    assert all(r["effort"] == "low" for r in runs)
    for task in WORKFLOWS:
        attempts = [r for r in runs if r["task"] == task and "fault" not in r]
        assert len({r["answer"] for r in attempts}) == 1
        assert workflow_verified(attempts[-1])
        assert all(not workflow_verified(r) for r in attempts[:-1])
    first = {r["task"]: r for r in reversed(runs)}
    assert sum(map(workflow_verified, first.values())) == 4
    (fault,) = [r for r in runs if "fault" in r]
    assert not workflow_verified(fault)
    assert fault["status"] == "unconfirmed"
    assert len(fault["steps"]) == 2
    assert fault["steps"][-1]["after"] == {"menu": "System"}


def test_replay_detects_wrong_intermediate_state_even_with_a_matching_final_state():
    row = next(r for r in recorded_runs() if r["task"] == "year-back")
    row["steps"][0]["after"] = {"day": "2027-01-03"}
    assert not workflow_verified(row)


def test_preflight_catches_a_late_invalid_step_without_acting():
    for answer in ("null", "bad", '[["Next day", {"day":"2027-01-01"}], ["Previous day", {"day":"2027-01-01"}]]'):
        run = run_workflow(
            dict(task="year-forward", answer=answer),
            lambda: pytest.fail("unexpected read"),
            dispatch=lambda _: pytest.fail("unexpected input"),
            wait=lambda: {},
        )
        assert run["status"] == "invalid"


def test_application_can_do_exactly_what_was_predicted_and_still_miss_the_goal():
    start = {"day": "2026-12-31"}
    wrong = {"day": "2026-12-30"}
    plan = dict(task="year-forward", answer=json.dumps([["Previous day", wrong], ["Next day", start]]))
    before, after = iter([start, wrong]), iter([wrong, start])
    run = run_workflow(plan, lambda: next(before), dispatch=lambda _: True, wait=lambda: next(after))
    assert run["status"] == "completed"
    assert not workflow_verified(run)


def test_replacement_shell_blocks_the_rest_of_the_plan():
    plan = next(r for r in recorded_runs() if r["task"] == "thread-restore")
    start = WORKFLOWS[plan["task"]]["start"]
    send = Mock(return_value=True)
    run = run_workflow(
        plan,
        lambda: start,
        dispatch=send,
        wait=lambda: dict(start, terminal="hidden", shell="changed"),
    )
    assert run["status"] == "unexpected change"
    send.assert_called_once_with("Toggle terminal drawer")
    assert not workflow_verified(run)


@pytest.mark.parametrize(
    "after, status",
    [
        ({}, "unconfirmed"),
        ({"messages_view": "conversations"}, "unconfirmed"),
        ({"messages_view": "navigation"}, "stale"),
    ],
)
def test_missing_evidence_or_interruption_prevents_follow_up(after, status):
    plan = next(r for r in recorded_runs() if r["task"] == "archive-return")
    send = Mock(return_value=True)
    run = run_workflow(plan, lambda: {"messages_view": "conversations"}, dispatch=send, wait=lambda: after)
    assert run["status"] == status
    send.assert_called_once_with("Main menu")


def test_wrong_menu_stops_before_the_final_action_even_when_already_at_destination():
    plan = next(r for r in recorded_runs() if r["task"] == "menu-tour" and r["model"] == TERRA)
    before = iter([{"menu": "root"}, {"menu": "Appearance"}])
    after = iter([{"menu": "Appearance"}, {"menu": "System"}])
    send = Mock(return_value=True)
    run = run_workflow(plan, lambda: next(before), dispatch=send, wait=lambda: next(after))
    assert run["status"] == "unconfirmed"
    assert send.call_args_list == [call("Appearance"), call("Back")]


def test_menu_case_normalization_does_not_forgive_wrong_actions_or_submenus():
    plan = dict(task="menu-tour", answer='[["System",{"menu":"system"}]]')
    root = {"menu": "root"}
    assert run_workflow(plan, lambda: root)["status"] == "dry-run"
    bad = dict(plan, answer='[["system",{"menu":"System"}]]')
    assert run_workflow(bad, lambda: root)["status"] == "invalid"
    wrong = run_workflow(plan, lambda: root, dispatch=lambda _: True, wait=lambda: {"menu": "Appearance"})
    assert wrong["status"] == "unconfirmed"


def test_gate_refusal_ends_the_sequence_before_readback():
    plan = next(r for r in recorded_runs() if r["task"] == "year-forward")
    run = run_workflow(
        plan, lambda: {"day": "2026-12-31"}, dispatch=lambda _: False, wait=lambda: pytest.fail("refused")
    )
    assert run["status"] == "refused"
    assert len(run["steps"]) == 1
