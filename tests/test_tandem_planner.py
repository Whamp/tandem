"""Exercise both subscription request formats without external calls."""

import asyncio
import json

import httpx
import pytest
from tests.test_chatgpt_provider import MemoryTransport, fake_codex, note

from freefall.providers import chatgpt
from tandem.eval.desktop import DATA, score
from tandem.eval.planner import DEEPSEEK, TERRA, Terra, plan


@pytest.mark.parametrize("effort", ["low", "medium", "high", "max"])
def test_go_requests_an_explicit_effort(monkeypatch, effort):
    async def post(self, url, *, headers, json):
        assert url == "https://opencode.ai/inference/go/openai/v1/chat/completions"
        assert json["model"] == "deepseek-v4.1-flash"
        assert json["reasoning_effort"] == effort
        assert headers["x-opencode-session"] == "test"
        choice = {"message": {"content": "answer"}, "finish_reason": "stop"}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"model": DEEPSEEK, "choices": [choice]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(plan("test", effort=effort, session="test")) == "answer"


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max", "ultra"])
def test_terra_sends_effort_on_the_turn(effort):
    async def respond(transport):
        await transport.from_codex.put(note("item/agentMessage/delta", delta="answer"))
        await transport.from_codex.put(note("turn/completed", turn={"status": "completed"}))

    async def check():
        transport = MemoryTransport()
        peer = asyncio.create_task(fake_codex(transport, respond))
        try:
            terra = Terra(
                TERRA, effort=effort, argv=["codex", "app-server"], transport_factory=lambda argv, cwd: transport
            )
            assert await plan("test", effort=effort, model=TERRA, terra=terra) == "answer"
            sent = {r["method"]: r.get("params", {}) for r in transport.sent}
            assert sent["thread/start"]["model"] == "gpt-6.1-terra"
            assert sent["thread/start"]["dynamicTools"] == []
            assert sent["turn/start"]["effort"] == effort
        finally:
            peer.cancel()
            await chatgpt.close_all()

    asyncio.run(check())


@pytest.mark.parametrize("model", [DEEPSEEK, TERRA])
def test_bad_evidence_does_not_earn_credit_for_the_right_action(model):
    saved = map(json.loads, (DATA / "desktop-answers.jsonl").read_text().splitlines())
    rows = [r for r in saved if r["model"] == model and r["effort"] == "low"]
    assert score(rows) == (14, 14, 3)
    by_name = {r["task"]: r for r in rows}
    by_name["calendar-next"]["answer"] = '["Next day","Wednesday, December 16"]'
    by_name["messages-missing"]["answer"] = "invalid"
    assert score(rows) == (14, 13, 2)
    with pytest.raises(ValueError):
        score(rows[:-1])
