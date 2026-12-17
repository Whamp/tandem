"""Offline checks of action outcomes. No hosted calls or desktop input."""

import json
from collections import Counter
from dataclasses import replace

import pytest

from tandem.eval.checkpoint import confirmed
from tandem.eval.effects import application_effects, panel_effects, status_effects
from tandem.eval.hosted import request_digest
from tandem.eval.replay import DATA
from tandem.eval.verify import evaluate, replay, status_match


def test_outcomes_cover_wrong_changes_missing_evidence_and_user_corrections():
    cases = application_effects() + panel_effects()
    assert Counter(c.expected for c in cases) == {True: 34, False: 73, None: 3}
    by_key = {c.key: c for c in cases}
    assert len(by_key) == len(cases)
    for case in cases:
        assert case.request("model") == replace(case, key="", expected=None).request("model")
        if case.key.endswith("/success"):
            assert case.before != case.after
        if case.key.endswith("/correct/success"):
            wrong = by_key[case.key.replace("correct/success", "open/other")]
            assert case.after == wrong.after and case.questions != wrong.questions
            assert case.expected and not wrong.expected
    perfect = {c.key: (float(bool(c.expected)),) * 3 for c in cases}
    result = evaluate(cases, perfect, 0.94)
    assert result["two_step"] == 8
    assert result["apps_confirmed"] == 10
    assert len(result["any_change"]["false_confirmations"]) == 31
    perfect["mail/open/success"] = (1, 1, 0.93)
    assert evaluate(cases, perfect, 0.94)["two_step"] == 7


def test_only_new_evidence_for_the_requested_item_can_count():
    cases = status_effects()
    assert Counter(c.expected for c in cases) == {True: 24, False: 60, None: 12}
    for c in cases:
        assert replace(c, literal="secret", expected=None).request("model") == c.request("model")
        assert status_match(replace(c, target="another item")) is False
    scores: dict[str, tuple[float, ...]] = {c.key: (0, float(c.expected is True), 0) for c in cases}
    for variant in ("missing", "other", "prior", "pending"):
        scores[f"status/record/{variant}"] = (1, 1, 1)
    result = evaluate(cases, scores, 0.94)
    assert result["fallback_calls"] == 48
    assert result["exact"]["confirmed"] == 12
    assert result["hybrid"]["confirmed"] == 24
    assert result["hybrid"]["false_confirmations"] == ["status/record/pending"]
    assert not result["hybrid"]["unsupported_confirmations"]
    assert result["wait_then_confirm"] == 11


def test_replay_requires_complete_probabilities_for_these_exact_requests(tmp_path):
    case, other = status_effects()[:2]
    path = tmp_path / "run.jsonl"
    request = case.request("model")
    answers = {k: {"noul": 0.99} for k in request["questions"]}
    row = dict(case=case.key, digest=request_digest(request), reply=dict(answers=answers))
    path.write_text(json.dumps(row))
    assert replay([case], "model", path)[case.key] == (0.99,) * 3
    with pytest.raises(ValueError, match="Incomplete"):
        replay([case, other], "model", path)
    with pytest.raises(ValueError, match="stale"):
        replay([replace(case, after="changed")], "model", path)
    path.write_text(json.dumps(row) + "\n" + json.dumps(row))
    with pytest.raises(ValueError, match="Duplicate"):
        replay([case], "model", path)
    answers["state"]["noul"] = 1.01
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="Invalid"):
        replay([case], "model", path)


def test_checkpoint_needs_stable_exact_agreement_on_a_new_result():
    check = dict(status="satisfied", stable=True, predicates=[dict(observed_json='{"label":"Zoom to 100%"}')])
    assert not confirmed("100%", ["110%"], ["100%"], check)
    check["predicates"] = [dict(observed_json='{"label":"100%"}')]
    assert confirmed("100%", ["110%"], ["100%"], check)
    assert not confirmed("100%", ["100%"], ["100%"], check)
    assert not confirmed("100%", ["110%"], ["110%"], check)
    assert not confirmed("100%", ["110%"], ["100%"], dict(check, stable=False))
    assert not confirmed("100%", ["110%"], ["100%"], dict(check, status="unknown"))


def test_live_routes_stop_at_the_first_unverified_step():
    routes = {}
    for row in map(json.loads, (DATA / "checkpoints.jsonl").read_text().splitlines()):
        steps = routes.setdefault(row["route"], [])
        assert all(steps)
        assert row["action"] in row["before"]
        result = confirmed(row["expect"], row["before"], row["after"], row["check"])
        assert result == row["confirmed"]
        steps.append(result)
    assert routes == {
        "verified/papers-edit": [True, True],
        "verified/papers-search": [False],
        "verified/view-edit": [False],
        "verified/xournal-mismatch": [False],
        "verified/xournal-read": [True, True, True],
        "verified/xournal-zoom": [True, False],
        "scoped/xournal-zoom": [True, True],
        "scoped/papers-search": [True, True],
    }
