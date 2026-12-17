"""Offline contracts for the synthetic control-selection experiment."""

import json
from math import inf

import pytest

from tandem.eval.cases import load_cases
from tandem.eval.hosted import MODELS, PLANNER, parse_choice, request_digest, selection_request
from tandem.eval.report import ambiguous_rows, baseline, choose_threshold, counts, read_log, score_model


def test_splits_hold_out_whole_tasks():
    cases = load_cases()
    calibration = {c.task for c in cases if c.calibration}
    held = {c.task for c in cases if not c.calibration}
    fresh = load_cases(validation=True)
    assert not calibration & held
    assert not (calibration | held) & {c.task for c in fresh}
    assert len({c.key for c in cases + fresh}) == len(cases + fresh)
    for case in cases + fresh:
        assert case.gold is None or case.gold in case.options
        assert len(case.shortlist) <= 19
        assert len(set(case.options)) == len(case.options)


def test_row_match_is_independent_of_position_and_refuses_ambiguity():
    tasks = {c.variant: c for c in load_cases() if c.task == "Download"}
    assert baseline(tasks["row"]) == baseline(tasks["reversed"]) == "Download [Budget]"
    assert baseline(tasks["ambiguous"]) is None
    assert baseline(tasks["missing"]) is None
    changed = next(c for c in load_cases() if c.variant == "focus")
    assert changed.options and not changed.shortlist and not changed.needs_call


def test_same_candidates_and_no_answer_metadata():
    case = next(c for c in load_cases() if c.variant == "missing")
    requests = [selection_request(case, model) for model in MODELS]
    assert all(options == requests[0][2] for _, _, options in requests)
    for _, body, _ in requests:
        assert case.key not in json.dumps(body)
        assert "gold" not in json.dumps(body)
    assert requests[-1][1]["model"] == PLANNER


def test_missing_is_deferred_and_bad_probabilities_are_rejected():
    row = {"type": "choice", "choice": "NONE", "probabilities": {"A": 0.1, "NONE": 0.9}}
    reply = {"answers": {"pick": row}}
    assert parse_choice(reply, {"A": "Export"}, False) == (None, 0.9)
    for broken in ({"A": 1}, {"A": 0.9, "NONE": 0.8}, {"A": -1, "NONE": 2}):
        row["probabilities"] = broken
        with pytest.raises(ValueError):
            parse_choice(reply, {"A": "Export"}, False)
    with pytest.raises(ValueError):
        parse_choice({"choices": [{"message": {"content": "Z"}}]}, {"A": "Export"}, True)


def test_wrong_accepts_count_even_when_the_target_is_missing():
    case = next(c for c in load_cases() if c.variant == "missing")
    stats = counts([(case, None), (case, case.options[0])])
    assert stats["accepted"] == stats["deferred"] == stats["wrong"] == 1
    assert stats["correct"] == 0
    assert stats["error_pct"] == 100


def test_calibration_can_disable_a_model_and_ignores_abstentions():
    case = load_cases()[0]
    good = {"pick": case.gold, "score": 0.915}
    wrong = {"pick": "other", "score": 0.8}
    assert choose_threshold([(case, wrong)]) == inf
    assert choose_threshold([(case, good), (case, wrong), (case, {"pick": None, "score": 1})]) == 0.91


def test_replay_rejects_changed_candidates_or_incomplete_runs(tmp_path):
    case = next(c for c in load_cases() if c.variant == "paraphrase")
    model = MODELS[0]
    _, body, _ = selection_request(case, model)
    log = tmp_path / "results.jsonl"
    row = {"case": case.key, "model": model, "digest": request_digest(body), "pick": None}
    log.write_text(json.dumps(row))
    assert read_log(log, [case], model)[case.key] == row
    log.write_text(json.dumps(dict(row, digest="stale")))
    with pytest.raises(ValueError, match="Stale"):
        read_log(log, [case], model)
    log.write_text("")
    with pytest.raises(ValueError, match="Incomplete"):
        read_log(log, [case], model)


def test_duplicate_row_guard_preserves_plural_row_labels():
    tasks = {c.variant: c for c in load_cases() if c.task == "Pin"}
    assert ambiguous_rows(tasks["ambiguous"])
    assert not ambiguous_rows(tasks["row"])
    assert not ambiguous_rows(tasks["reversed"])


def test_replay_counts_only_incremental_picks_and_separates_the_first_request():
    cases = [
        c for c in load_cases() if c.task == "Export" and c.variant in {"literal", "paraphrase", "alternate", "missing"}
    ]
    literal, first, second, missing = cases
    simple = {c.key: baseline(c) for c in cases}
    log = {
        first.key: dict(cold=True, ms=500, pick="Export", score=0.9, cost=0.01),
        second.key: dict(cold=False, ms=100, pick="Export", score=0.79, cost=0.01),
        missing.key: dict(cold=False, ms=150, pick=None, score=0.99, cost=0.01),
    }
    report = score_model(cases, simple, log, 0.8)
    assert simple[literal.key] == "Export"
    assert report["held"]["correct"] == 2
    assert report["extra"]["correct"] == 1
    assert report["extra"]["deferred"] == 2
    assert report["per_extra_correct"] == 0.03
    assert (report["cold_ms"], report["median_ms"], report["p95_ms"]) == (500, 125, 150)
