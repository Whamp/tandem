"""Check recorded app outcomes and policy replay without a running desktop."""

import json
from collections import Counter
from dataclasses import replace

from freefall.commands import element_name
from tandem.eval.apps import load_workflows, score_workflows
from tandem.eval.replay import DATA, MODELS, exact, frame_key, load_tables, request


def test_workflows_reference_captured_states_and_enabled_actions():
    frames = load_tables(DATA / "app_frames.jsonl")
    for task in map(json.loads, (DATA / "apps.jsonl").read_text().splitlines()):
        assert task["evidence"] and task["expected"]
        assert len(task["frames"]) == len(task["expected"]) + 1
        assert task["frames"][-1] in frames
        assert (task["expected"][-1] is None) == (task["outcome"] == "stopped")
    for plan in ("plans", "intent", "revised", "next"):
        cases, tables, outcomes = load_workflows(plan)
        assert len({c.key for c in cases}) == len(cases) == 38
        assert Counter(outcomes.values()) == dict(verified=8, stopped=5, denied=2, unchanged=2, unverified=1)
        for case in cases:
            if case.gold is not None:
                assert case.gold in case.options
                assert tables[frame_key(case)].elements[int(case.gold)].get("enabled", True)


def test_correct_picks_cannot_turn_a_denial_or_unchanged_screen_into_success():
    cases, tables, outcomes = load_workflows("plans")
    log = {c.key: {"pick": c.gold, "score": 1.0} for c in cases}
    proposed = [replace(c, target="try") for c in cases]
    result = score_workflows(proposed, tables, outcomes, log, "model")
    assert result["paths"] == outcomes
    assert result["model_calls"] == len(cases)
    assert tables["calc-correct-1"] == tables["calc-correct-4"]


def test_modal_dialog_keeps_disabled_next_and_filename_visible():
    cases, tables, _ = load_workflows("plans")
    step = next(c for c in cases if frame_key(c) == "xournal-modal-2")
    table = tables[frame_key(step)]
    assert step.target == "Next" and step.gold is None and exact(step, table) is None
    _, body, _ = request(step, MODELS[0], tables=tables, rows=False)
    assert "Orchard_annotated" in body["state"][1]
    assert "Next" in body["questions"]["pick"]["criteria"]["E57"]
    assert table.elements[57]["enabled"] is False
    assert step.task not in json.dumps(body)


def test_fallback_only_asks_about_reached_unresolved_steps():
    cases, tables, _ = load_workflows("plans")
    search = [c for c in cases if c.task == "papers-search"]
    first, second = search
    assert (first.gold, second.gold) == ("10", "12")
    assert element_name(tables[frame_key(second)].elements[9]) == "Close"
    outcomes = {"papers-search": "verified"}
    assert score_workflows(search, tables, outcomes, {}, "fallback")["model_calls"] == 0
    described = [first, replace(second, target="dismiss search")]
    for pick, score, expected in [("12", 0.94, "verified"), ("12", 0.93, "early stop"), ("9", 0.97, "wrong pick")]:
        log = {second.key: {"pick": pick, "score": score}}
        result = score_workflows(described, tables, outcomes, log, "fallback")
        assert result["model_calls"] == 1
        assert result["paths"][first.task] == expected

    # No log exists for the later step. A bad prefix must end the path immediately.
    for target, expected in [("NONE", "early stop"), ("Close", "wrong pick")]:
        result = score_workflows([replace(first, target=target), described[1]], tables, outcomes, {}, "fallback")
        assert result["paths"][first.task] == expected
        assert result["model_calls"] == 0
