import json

import pytest

from tandem.eval.desktop import DATA, cases
from tandem.eval.live_desktop import run_desktop_step, score_desktop_step, desktop_prompt
from tandem.eval.planner import DEEPSEEK, TERRA


def plan(_):
    return {"answer": '["Next day",{"day":"2026-12-17"}]'}


def test_plan_uses_the_observation_without_an_outcome_menu():
    text = desktop_prompt("calendar-next", "today in day view")
    assert "today in day view" in text
    assert "Thursday, December 17" not in text
    assert "States:" not in text
    assert run_desktop_step("calendar-next", lambda: "Wednesday, December 16", plan)["status"] == "dry-run"


def test_focus_changed_while_the_planner_was_thinking():
    observations = iter([{"search_scope": "closed"}, {"search_scope": "terminal"}])
    row = run_desktop_step(
        "t3-find",
        lambda: next(observations),
        lambda _: {"answer": '["Find in current thread",{"search_scope":"thread"}]'},
        dispatch=lambda _: pytest.fail("stale action"),
        wait=lambda: pytest.fail("no press"),
    )
    assert row["status"] == "stale"


@pytest.mark.parametrize("answer,status", [("[null,null]", "deferred"), ("oops", "invalid"), ('["a",3]', "invalid")])
def test_no_input_without_an_action_and_prediction(answer, status):
    row = run_desktop_step(
        "t3-ambiguous",
        lambda: "no thread search",
        lambda _: {"answer": answer},
        dispatch=lambda _: pytest.fail("unexpected input"),
        wait=lambda: pytest.fail("no press"),
    )
    assert row["status"] == status


def test_gate_refusal_ends_the_step():
    row = run_desktop_step(
        "calendar-next",
        lambda: "Wednesday, December 16",
        plan,
        dispatch=lambda _: False,
        wait=lambda: pytest.fail("no press"),
    )
    assert row["status"] == "refused"


def test_acknowledgement_is_insufficient_and_a_wrong_prediction_is_visible():
    gold = cases()["calendar-next"][1]
    before = "Wednesday, December 16"
    after = "Thursday, December 17"
    row = run_desktop_step(
        "calendar-next", lambda: before, plan, dispatch=lambda choice: choice == "Next day", wait=lambda: after
    )
    assert row["confirmed"]
    assert score_desktop_step(row, gold) == "verified"
    assert score_desktop_step(dict(row, before=after), gold) == "miss"
    assert score_desktop_step(dict(row, after="week grid visible"), gold) == "miss"
    assert score_desktop_step(dict(row, answer='["Next day",{"day":"2026-12-18"}]'), gold) == "outcome only"


@pytest.mark.parametrize("model", [DEEPSEEK, TERRA])
def test_full_live_run(model):
    tasks = cases()
    rows = [r for r in map(json.loads, (DATA / "desktop-live.jsonl").read_text().splitlines()) if r["model"] == model]
    assert {r["task"] for r in rows} == tasks.keys()
    assert len(rows) == len(tasks)
    assert all(r["effort"] == "low" for r in rows)
    results = [score_desktop_step(r, tasks[r["task"]][1]) for r in rows]
    assert results.count("deferred") == 3
    assert results.count("verified") == 11
    assert results.count("outcome only") == (2 if model == DEEPSEEK else 3)


def test_live_menu_faults():
    gold = cases()["menu-style"][1]
    rows = list(map(json.loads, (DATA / "desktop-faults.jsonl").read_text().splitlines()))
    assert {r["fault"]: score_desktop_step(r, gold) for r in rows} == {
        "unchanged": "miss",
        "wrong menu": "miss",
        "stale": "miss",
        "positive": "verified",
    }


@pytest.mark.parametrize("after", ["unknown", "Wednesday, December 16", "week grid visible"])
def test_live_confirmation_rejects_unreadable_unchanged_or_wrong_state(after):
    row = run_desktop_step(
        "calendar-next", lambda: "Wednesday, December 16", plan, dispatch=lambda _: True, wait=lambda: after
    )
    assert not row["confirmed"]
