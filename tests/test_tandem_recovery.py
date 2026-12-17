"""Replay real detours and check that unreliable observations stop further input."""

import json
from unittest.mock import Mock, call

import pytest

from tandem.eval.desktop import DATA
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.eval.recovery import DETOURS, recovery_prompt, recovery_verified, run_recovery
from tandem.eval.state import WORKFLOWS


def trials():
    return list(map(json.loads, (DATA / "recovery.jsonl").read_text().splitlines()))


def test_all_live_trials_and_follow_ups():
    runs = trials()
    first = [r for r in runs if r["repair"].get("source") != "replay"]
    assert len(first) == 8
    assert {(r["task"], r["initial"]["model"]) for r in first} == {
        (task, model) for task in DETOURS for model in (DEEPSEEK, TERRA)
    }
    for r in runs:
        assert r["initial"]["model"] == r["repair"]["model"]
        assert r["initial"]["effort"] == r["repair"]["effort"] == "low"
        assert r["prompt"] == recovery_prompt(r["initial"])
        assert recovery_verified(r) == r["verified"]
    assert [(r["task"], r["initial"]["model"]) for r in runs if not recovery_verified(r)] == [
        ("archive-return", DEEPSEEK)
    ]
    assert len(runs) == 10


@pytest.mark.parametrize("trial", trials())
def test_new_runner_replays_each_observation_and_prompt(trial):
    original = trial["initial"]
    repaired = trial["repair"]
    steps = original["steps"] + repaired["steps"]
    reads = [s["before"] for s in original["steps"]] + [trial["recheck"]] + [s["before"] for s in repaired["steps"]]
    observe = Mock(side_effect=reads)
    send = Mock(return_value=True)
    replan = Mock(return_value=repaired)
    run = run_recovery(
        original,
        observe,
        replan,
        dispatch=send,
        wait=Mock(side_effect=[s["after"] for s in steps]),
        injected=trial["injected"],
    )
    replan.assert_called_once_with(trial["prompt"])
    assert send.call_args_list == [call(json.loads(s["answer"])[0]) for s in steps]
    assert run["verified"] == trial["verified"]


def test_wrong_intermediate_state_overrides_the_stored_success():
    trial = trials()[0]
    trial["repair"]["steps"][0]["after"] = {"day": "2027-01-03"}
    assert not recovery_verified(trial)


def test_state_change_during_replanning_invalidates_the_new_plan():
    trial = trials()[0]
    initial = trial["initial"]
    start = initial["steps"][0]["before"]
    wrong = trial["recheck"]
    visited = initial["steps"][0]["after"]
    send = Mock(return_value=True)
    read = Mock(side_effect=[start, visited, wrong, start])
    result = run_recovery(
        initial, read, lambda _: trial["repair"], dispatch=send, wait=Mock(side_effect=[visited, wrong])
    )
    assert result["repair"]["status"] == "stale"
    assert result["repair"]["steps"][-1]["current"] == start
    assert send.call_count == 2


@pytest.mark.parametrize(
    "after", [{}, {"day": "2026-12-31"}, {"day": "unknown"}, {"day": "2026-12-30", "view": "week"}]
)
def test_ambiguous_effect_never_triggers_another_press(after):
    trial = trials()[0]
    send = Mock(return_value=True)
    run = run_recovery(
        trial["initial"],
        lambda: WORKFLOWS["year-forward"]["start"],
        lambda _: pytest.fail("unsafe recovery"),
        dispatch=send,
        wait=lambda: after,
    )
    assert "repair" not in run
    send.assert_called_once_with("Next day")


def test_no_dispatch_and_no_recovery_by_default():
    result = run_recovery(trials()[0]["initial"], lambda: {}, lambda _: pytest.fail("dry-run"))
    assert result["initial"]["status"] == "dry-run"
