"""Check the Fireworks request paths offline."""

import asyncio

import httpx
import pytest

from freefall.types import Message
from tandem.eval.planner import plan
from tandem.fireworks import FIREWORKS, FireworksPlanner


def test_fireworks_stream_keeps_reasoning_and_omits_images(monkeypatch):
    monkeypatch.setenv("FIREWORKS_NEXUS_API_KEY", "example")
    provider = FireworksPlanner()
    payload = provider.payload([Message("user", "Save")], [object()], 400)
    assert provider.headers()["authorization"] == "Bearer example"
    assert not provider.supports_images
    assert payload["messages"] == [{"role": "user", "content": "Save"}]
    assert payload["model"] == "accounts/fireworks/models/deepseek-v4p1-flash-1214"
    assert payload["reasoning_effort"] == "low"
    assert "max_tokens" not in payload and "max_completion_tokens" not in payload


def test_fireworks_eval_uses_vault_and_checks_returned_model(monkeypatch):
    monkeypatch.delenv("FIREWORKS_NEXUS_API_KEY", raising=False)
    returned_model = FIREWORKS

    async def post(self, url, *, headers, json):
        assert url == "https://api.fireworks.ai/inference/v1/chat/completions"
        assert "x-opencode-session" not in headers
        assert "authorization" not in headers
        assert json["model"] == f"accounts/fireworks/routers/{FIREWORKS}"
        assert json["reasoning_effort"] == "low"
        assert "max_tokens" not in json and "max_completion_tokens" not in json
        choice = {"message": {"content": "answer"}, "finish_reason": "stop"}
        return httpx.Response(
            200, request=httpx.Request("POST", url), json={"model": returned_model, "choices": [choice]}
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(plan("test", model=FIREWORKS, effort="low")) == "answer"
    returned_model = "another-model"
    with pytest.raises(ValueError, match="Unexpected model"):
        asyncio.run(plan("test", model=FIREWORKS, effort="low"))
    with pytest.raises(ValueError, match="Unsupported"):
        asyncio.run(plan("test", model=FIREWORKS, effort="none"))


def test_fireworks_replays_cover_each_task_and_preserve_the_recovery_miss():
    import json

    from tandem.eval.desktop import DATA, score
    from tandem.eval.recovery import DETOURS
    from tandem.eval.state import WORKFLOWS
    from tandem.eval.workflows import matches_recorded_workflow, parse_workflow

    def rows(name):
        saved = map(json.loads, (DATA / f"{name}.jsonl").read_text().splitlines())
        return [row for row in saved if row["model"] == FIREWORKS and row["effort"] == "low"]

    for name in ("desktop-answers", "fireworks-stream"):
        assert score(rows(name)) == (14, 14, 3)
    workflows = rows("fireworks-workflows")
    assert sorted(row["task"] for row in workflows) == sorted(WORKFLOWS)
    assert all(matches_recorded_workflow(row) for row in workflows)
    repairs = rows("fireworks-recovery")
    assert sorted(row["task"] for row in repairs) == sorted(DETOURS)
    misses = [r["task"] for r in repairs if parse_workflow(r["task"], r["answer"]) != DETOURS[r["task"]][2]]
    assert misses == ["archive-return"]
    documents = rows("fireworks-documents")
    references = {r["name"]: r["plan"] for r in map(json.loads, (DATA / "low.jsonl").read_text().splitlines())}
    assert {row["task"]: json.loads(row["answer"]) for row in documents} == references
