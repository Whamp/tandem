"""Offline regression checks for paired candidate selection and missing controls."""

from dataclasses import replace

import pytest

from tandem.eval.cases import Case
from tandem.eval.contrast import contrast_cases, focus_cases, large_cases
from tandem.eval.filtering import filtered
from tandem.eval.screens import screen_request, screens
from tandem.eval.study import MODELS, large_request, summarize


def test_guard_checks_full_list_and_keeps_unrelated_buttons():
    options = ("Play [Mix]", "Stop", *[f"Other {i}" for i in range(20)], "Play [Jazz]")
    case = Case("control", "Play", "example", False, "Mix up the playback order", options, None)
    assert "Stop" in filtered(case).options
    assert not any(t.startswith("Play") for t in filtered(case).options)
    named = replace(case, target="Start playback for Jazz")
    assert "Play [Jazz]" in filtered(named).options
    duplicate = replace(named, options=("Play [Jazz]", "Play [Jazz]"))
    assert not filtered(duplicate).options


def test_guard_checks_scope_and_direction_without_using_the_answer():
    options = ("Move right", "Move left", "Move all right", "Move right to workspace 4")
    case = Case("desktop", "test", "example", False, "Move right to workspace 3", options, None)
    assert filtered(case).options == ("Move right",)
    assert filtered(replace(case, gold="Move left")).options == filtered(case).options


def test_contrasts_swap_order_without_changing_the_candidates_or_answer():
    cases = contrast_cases()
    assert len({c.key for c in cases}) == 240
    for case, reverse in zip(cases[::2], cases[1::2], strict=True):
        assert (case.target, case.gold, case.shortlist) == (reverse.target, reverse.gold, reverse.shortlist[::-1])
        assert case.gold is None or case.gold in case.shortlist
    assert sum(c.gold is None for c in cases) == 120


def test_full_list_recovers_options_lost_to_word_overlap():
    cases = large_cases()
    assert len(cases) == 180
    for present, missing in zip(cases[::2], cases[1::2], strict=True):
        assert present.target == missing.target
        assert len(present.options) == len(missing.options) == 90
        assert set(present.options) - set(missing.options) == {present.gold}
    dropped = next(c for c in cases if c.gold and c.gold not in c.shortlist)
    assert dropped.gold in large_request(dropped, MODELS[0], full=True)[2].values()
    assert dropped.gold not in large_request(dropped, MODELS[0], full=False)[2].values()


def test_labels_hide_row_state_and_slot_identity_is_preserved():
    first, second, disabled, missing = screens()[:4]
    requests = [screen_request(c, MODELS[0], mode="labels") for c in (first, second, disabled, missing)]
    assert all(body == requests[0][1] for _, body, _ in requests)
    assert first.options.index(first.gold) != second.options.index(second.gold)
    assert disabled.gold is missing.gold is None
    assert screen_request(disabled, MODELS[0], mode="structured")[1] != requests[0][1]
    assert list(requests[0][2].values()) == list(first.options)


def test_focused_event_does_not_supply_the_missing_row():
    neutral, focused, absent, stale = focus_cases()[:4]
    assert neutral.options == focused.options and absent.options == stale.options
    assert filtered(focused).options == ("Reschedule [Crit]",)
    assert not filtered(stale).options


def test_unavailable_errors_count_separately_and_failed_calls_do_not_score():
    rows = focus_cases()[:4]
    log = {c.key: dict(pick=c.options[0], score=1.0, cold=False, ms=1, cost=0) for c in rows}
    assert rows[0].gold is not None
    log[rows[0].key]["pick"] = rows[0].gold
    log[rows[1].key]["pick"] = next(t for t in rows[1].options if t != rows[1].gold)
    stats = summarize(rows, log, 0.94, False)
    assert (stats["correct"], stats["wrong_target"], stats["false_accept"]) == (1, 1, 2)
    log[rows[0].key]["error"] = "HTTPStatusError"
    with pytest.raises(ValueError, match="Failed request"):
        summarize(rows, log, 0.94, False)
