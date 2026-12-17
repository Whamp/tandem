"""Replay closed-loop outcomes without a desktop or hosted service."""

import json

import pytest

from tandem.eval.persistent import expectation, replay_session, verified_step
from tandem.eval.replay import DATA


def sessions(run):
    source = "low.jsonl" if run.endswith("-low") else "sessions.jsonl"
    rows = map(json.loads, (DATA / source).read_text().splitlines())
    return {r["name"]: r for r in rows if r["run"] == run}


def test_fresh_and_acknowledged_are_both_required():
    before = [("text", "of 8, PDF Page 1")]
    after = [("text", "of 8, PDF Page 2")]
    expected = expectation("xournal", "2", before)
    check = dict(status="satisfied", stable=True, predicates=[dict(observed_json='{"label":"of 8, PDF Page 2"}')])
    assert verified_step(expected, before, after, check, acknowledged=True, fresh=True)
    assert not verified_step(expected, before, after, check, acknowledged=True, fresh=False)
    assert not verified_step(expected, before, after, check, acknowledged=False, fresh=True)
    with pytest.raises(ValueError):
        expectation("xournal", "2", [])


def test_direction_requires_an_unambiguous_change_with_matching_readback():
    before = [("slider", "100%"), ("button", "Zoom to 100%")]
    after = [("slider", "110%")]
    check = dict(status="satisfied", stable=True, predicates=[dict(observed_json='{"label":"110%"}')])

    def accepts(direction, current):
        return verified_step(("slider", direction), before, current, check, acknowledged=True, fresh=True)

    assert accepts("+", after)
    assert not accepts("-", after)
    assert not accepts("+", before)
    assert not accepts("+", after + [("slider", "120%")])
    assert not accepts("+", [("slider", "120%")])


def test_session_stops_on_missing_action_wrong_page_and_no_visible_change():
    runs = sessions("measured")
    counts = {name: len(replay_session(row)) for name, row in runs.items()}
    assert sum(counts.values()) == 36
    assert {k: n for k, n in counts.items() if n < len(runs[k]["plan"])} == {
        "papers-search": 1,
        "xournal-wrong": 0,
        "view-edit": 0,
    }
    wrong = runs["xournal-wrong"]
    wrong["observations"].append(runs["xournal-read"]["observations"][1])
    with pytest.raises(ValueError, match="Invalid continuation"):
        replay_session(wrong)


@pytest.mark.parametrize("run", ["repeat", "go-low", "terra-low"])
def test_live_planner_reached_the_requested_states_in_order(run):
    # Independent of the planner's output. In particular a direction check alone
    # cannot establish the right number of increments or that the page stayed put.
    pages = {
        "xournal-read": [(2, 100), (4, 100), (1, 100)],
        "xournal-step": [(2, 100), (2, 110), (3, 110)],
        "xournal-return": [(1, 110), (4, 110), (4, 100)],
        "xournal-end": [(4, 100), (4, 110)],
        "xournal-backtrack": [(4, 100), (1, 100)],
    }
    runs = sessions(run)
    assert set(runs) == set(pages) | {"papers-search", "papers-edit"}
    for name, row in runs.items():
        assert len(replay_session(row)) == len(row["plan"])
        screens = [r["after"] for r in row["observations"]]
        if name in pages:
            for screen, (page, zoom) in zip(screens, pages[name], strict=True):
                assert ["text", f"of 4, PDF Page {page}"] in screen
                assert ["slider", f"{zoom}%"] in screen
        elif name == "papers-search":
            if run == "repeat":
                assert row["missing"] == ["Close Menu", "1"]
            assert row["plan"] == [["Search", "Perform a Search"], ["Search", "1"]]
            assert ["text", "1"] in screens[1] and ["text", "Perform a Search"] not in screens[1]
        else:
            assert ["button", "Close Menu"] in screens[0]
            assert ["button", "Edit Document"] in screens[1]
