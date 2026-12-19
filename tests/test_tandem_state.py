"""Replay the property experiment and challenge the verifier with wrong outcomes."""

import json

import pytest

from tandem.eval.desktop import DATA, cases
from tandem.eval.live_desktop import run_desktop_step, score_desktop_step
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.eval.state import state_confirmed, state_prompt
from tandem.eval.state_study import recorded_states, replay_predictions, search_trials
from tandem.fireworks import FIREWORKS


def test_hidden_is_distinct_from_unknown():
    text = state_prompt("t3-find", "no thread search")
    assert '"search_scope": "closed"' in text
    assert "no thread search" not in text
    row = run_desktop_step("t3-find", lambda: {}, lambda _: pytest.fail("missing evidence"))
    assert row["status"] == "unreadable"


@pytest.mark.parametrize(
    "answer",
    [
        ["System", "Logout"],
        ["System", {"menu": "root"}],
        ["System", {"panel": "audio"}],
        ["System", {"menu": "System", "other": "x"}],
        ["System", {"menu": "Logout"}],
        ["Unlisted", {"menu": "System"}],
    ],
)
def test_bad_expectations_stop_before_dispatch(answer):
    row = run_desktop_step(
        "menu-power",
        lambda: {"menu": "root"},
        lambda _: {"answer": json.dumps(answer)},
        dispatch=lambda _: pytest.fail("invalid plan dispatched"),
        wait=lambda: {},
    )
    assert row["status"] == "invalid"


def test_calendar_date_is_measured_and_not_limited_to_benchmark_dates():
    row = run_desktop_step(
        "calendar-next",
        lambda: {"day": "2028-02-28"},
        lambda _: {"answer": '["Next day",{"day":"2028-02-29"}]'},
        dispatch=lambda _: True,
        wait=lambda: {"day": "2028-02-29"},
    )
    assert row["confirmed"]
    assert score_desktop_step(row, cases()["calendar-next"][1]) == "miss"


def test_thread_search_requires_the_right_scope():
    answer = ["Find in current thread", {"search_scope": "thread"}]
    before = {"search_scope": "closed"}
    for after in [{}, before, {"search_scope": "terminal"}, {"search_scope": "browser"}, {"terminal": "visible"}]:
        assert not state_confirmed("t3-find", before, after, answer)
    assert state_confirmed("t3-find", before, {"search_scope": "thread", "terminal": "visible"}, answer)


@pytest.mark.parametrize("model", [DEEPSEEK, TERRA, FIREWORKS])
def test_all_recorded_transitions_and_counterexamples(model):
    states = recorded_states()
    rows = [r for r in map(json.loads, (DATA / "state-plans.jsonl").read_text().splitlines()) if r["model"] == model]
    assert replay_predictions(rows) == {"verified": 14, "deferred": 3}
    for row in rows:
        task = row["task"]
        before, expected = states[task]
        if expected is None:
            continue
        answer = json.loads(row["answer"])
        for alternative in {before, "unknown", *(s for _, s in states.values() if s and s != expected)}:
            assert not state_confirmed(task, before, alternative, answer)


def test_new_predictions_against_live_menu_faults():
    plan = ["Appearance", {"menu": "Appearance"}]
    for row in map(json.loads, (DATA / "desktop-faults.jsonl").read_text().splitlines()):
        if row["status"] == "observed":
            assert state_confirmed("menu-style", row["before"], row["after"], plan) == (row["fault"] == "positive")


def test_search_effort_trials():
    results = search_trials()
    for effort in ("low", "medium"):
        assert results["original", effort] == {"attempts": 5, "correct action": 3, "verified": 0}
        assert results["properties", effort] == {"attempts": 5, "correct action": 5, "verified": 5}


def test_live_observations_verify_saved_plans():
    tasks = cases()
    plans = {
        (r["model"], r["task"]): r["answer"]
        for r in map(json.loads, (DATA / "state-plans.jsonl").read_text().splitlines())
    }
    rows = list(map(json.loads, (DATA / "state-live.jsonl").read_text().splitlines()))
    assert len(rows) == 16
    for model in (DEEPSEEK, TERRA):
        assert len({r["task"] for r in rows if r["model"] == model}) == 8
    for row in rows:
        assert row["answer"] == plans[row["model"], row["task"]]
        assert row["confirmed"] and score_desktop_step(row, tasks[row["task"]][1]) == "verified"


def test_correctly_predicted_wrong_menu_is_still_a_task_failure():
    row = run_desktop_step(
        "menu-style",
        lambda: {"menu": "root"},
        lambda _: {"answer": '["System",{"menu":"System"}]'},
        dispatch=lambda _: True,
        wait=lambda: {"menu": "System"},
    )
    assert row["confirmed"]
    assert score_desktop_step(row, cases()["menu-style"][1]) == "miss"


@pytest.mark.parametrize(
    ("task", "wrong_result"),
    [
        ("t3-find", {"search_scope": "terminal"}),
        ("messages-menu", {"messages_view": "archive"}),
        ("calendar-next", {"day": "2026-12-15"}),
        ("browser-files", {"url": "chrome://history/"}),
        ("menu-style", {"menu": "System"}),
        ("apps-nightly", {"focused_app": "T3 Code"}),
        ("shell-audio", {"panel": "calendar"}),
    ],
)
def test_same_app_near_misses(task, wrong_result):
    before, _ = recorded_states()[task]
    saved = map(json.loads, (DATA / "state-plans.jsonl").read_text().splitlines())
    plans = [row for row in saved if row["task"] == task]
    assert {row["model"] for row in plans} == {DEEPSEEK, TERRA, FIREWORKS}
    for row in plans:
        assert not state_confirmed(task, before, wrong_result, json.loads(row["answer"]))
