"""Offline contract checks for the Omarchy replay. No input or hosted requests."""

import json
from collections import Counter
from dataclasses import replace

from freefall.commands import element_name
from freefall.elements import parse_table
from tandem.eval.cases import Case
from tandem.eval.chooser import chooser_cases, chooser_request
from tandem.eval.replay import (
    DATA,
    Log,
    MODELS,
    cases_for,
    controls,
    exact,
    frame_key,
    interrupted_picks,
    load_tables,
    request,
    score,
    trace_results,
)

TABLES = load_tables()
CASES = cases_for(TABLES)
BY_STAGE = {(c.task, c.variant): c for c in CASES}


def test_recorded_targets_and_stop_points() -> None:
    assert {frame_key(c) for c in CASES} == set(TABLES)
    assert len(TABLES) == 84
    assert len(CASES) == len(BY_STAGE) == 94
    assert sum(c.gold is None for c in CASES) == 36
    for c in CASES:
        if c.gold:
            assert c.gold in c.options
            assert TABLES[frame_key(c)].elements[int(c.gold)].get("enabled", True)
    oracle = trace_results(CASES, {c.key: c.gold for c in CASES})
    assert len(oracle) == 10
    assert Counter(v for routes in oracle.values() for v in routes.values()) == {"completed": 28, "stopped": 36}


def test_stopping_too_soon_and_wrong_first_step_both_fail() -> None:
    stops = trace_results(CASES, {c.key: None for c in CASES})
    assert all(v == "early defer" for routes in stops.values() for v in routes.values())
    picks = {c.key: c.gold for c in CASES}
    picks["control/mail/start"] = "2"
    assert set(trace_results(CASES, picks)["mail"].values()) == {"wrong"}


def test_correction_preserves_screen_but_invalidates_previous_choice() -> None:
    old = BY_STAGE["mail", "ready"]
    new = BY_STAGE["mail", "corrected"]
    assert (old.gold, new.gold) == ("4", "11")

    def body(case):
        return request(case, MODELS[0], tables=TABLES, rows=False)[1]

    assert body(old)["state"][1] == body(new)["state"][1]
    assert body(old)["state"][0] != body(new)["state"][0]
    assert body(old) == body(replace(old, gold=None, calibration=True))
    assert "mail-ready" not in json.dumps(body(old))


def test_delayed_pick_can_be_a_valid_number_in_three_wrong_contexts() -> None:
    # Reply to Leah becomes Reply all on a different row after a reorder.
    assert TABLES["mail-reversed"].elements[4]["title"] == "Reply all"
    assert BY_STAGE["mail", "reversed"].gold == "16"
    log: Log = {c.key: dict(score=1.0, pick=None, ms=80) for c in CASES}
    log["control/mail/ready"]["pick"] = "4"
    assert interrupted_picks(CASES, log, 50) == {"late": 1, "reversed": 1, "corrected": 1, "window": 1}
    assert not interrupted_picks(CASES, log, 100)


def test_row_match_and_filename_override_have_distinct_scope() -> None:
    for stage in ("ready", "corrected", "reversed", "disabled", "ambiguous", "missing"):
        c = BY_STAGE["mail", stage]
        table = TABLES[frame_key(c)]
        assert exact(c, table) == c.gold
        assert exact(c, table, cells_only=True) is None
    c = BY_STAGE["attach", "ready"]
    assert exact(c, TABLES[frame_key(c)], cells_only=True) == "18"
    assert exact(c, TABLES["attach-missing"], cells_only=True) is None
    empty = {c.key: dict(pick=None, score=1.0) for c in CASES}
    assert score(CASES, TABLES, empty, "cells")["correct"] == 4


def test_pdf_arranger_same_screen_different_selected_file() -> None:
    main = parse_table(dict(table="main", frame_seq=0, **json.loads((DATA / "pdf.json").read_text())["main"]))
    start = Case("control", "pdf", "start", False, "Import", controls(main), "2")
    assert exact(start, main) == start.gold
    table, cases = chooser_cases()
    assert element_name(table.elements[104]) == "Open"
    assert len(cases) == 9
    assert sum(c.gold is not None for c in cases) == 3
    for item, number in (("1", "14"), ("7", "65"), ("9", "81")):
        choose = Case("control", "pdf", "ready", False, f"Invoice {int(item):02}.pdf", controls(table), number)
        assert exact(choose, table, cells_only=True) == number
        group = [c for c in cases if c.variant == item]
        raw = [chooser_request(c, MODELS[0], table=table, with_state=False)[1] for c in group]
        assert raw[0] == raw[1] == raw[2]
        assert {c.gold for c in group} == {"104", None}
        for c in group:
            state = chooser_request(c, MODELS[0], table=table, with_state=True)[1]["state"]
            assert state[:-1] == raw[0]["state"]
            assert (state[-1] == f"Selected files: Invoice {int(item):02}.pdf") == (c.gold == "104")
