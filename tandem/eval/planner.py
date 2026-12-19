"""Subscription planners for the persistent-session experiment only."""

from typing import Any
from uuid import uuid4

import httpx

from freefall.providers import chatgpt
from freefall.types import Message
from tandem.eval.traces import recording
from tandem.fireworks import FIREWORKS, FIREWORKS_BY_ID, FIREWORKS_STANDARD, FireworksPlanner
from tandem.pi_planner import PiRpcPlanner
from tandem.usage import api_usage, token_counts

DEEPSEEK = "deepseek-v4.1-flash"
TERRA = "gpt-6.1-terra"
GO_URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"
EFFORTS = {
    FIREWORKS: ("low",),
    FIREWORKS_STANDARD: ("low",),
    DEEPSEEK + "-fast": ("low",),
    DEEPSEEK: ("low", "medium", "high", "max"),
    TERRA: ("low", "medium", "high", "xhigh", "max", "ultra"),
}


class Terra(chatgpt.ChatGPTProvider):
    """Use Freefall's signed-in Codex client to return plans without command tools."""

    def _thread_params(self, instructions: str) -> dict[str, Any]:
        params = super()._thread_params("Return only the requested answer. Do not use tools.")
        params["dynamicTools"] = []
        return params


async def plan(
    prompt: str,
    *,
    effort: str,
    model: str = DEEPSEEK,
    terra: Terra | PiRpcPlanner | None = None,
    session: str | None = None,
    usage: dict | None = None,
) -> str:
    """Request text from the selected subscription planner."""
    with recording("planner", model=model, effort=effort, prompt=prompt) as trace:
        counts = usage if usage is not None else {}
        answer = await request_plan(prompt, effort, model, terra, session, counts)
        if counts:
            trace["usage"] = counts
        trace["answer"] = answer
        return answer


async def request_plan(
    prompt: str, effort: str, model: str, terra: Terra | PiRpcPlanner | None, session: str | None, usage: dict
) -> str:
    if model not in EFFORTS or effort not in EFFORTS[model]:
        raise ValueError("Unsupported planner or effort")
    if model == TERRA:
        if isinstance(terra, PiRpcPlanner):
            if terra.model != f"openai/{TERRA}" or terra.thinking != effort:
                raise ValueError("Expected a matching Pi client")
            terra.reset()
            lines = terra.stream_turn(prompt, system_prompt="Return only the requested JSON.")
            answer = "\n".join([line async for line in lines])
            usage.update(token_counts(terra.last_metrics))
            return answer
        if terra is None or terra.model != TERRA or terra.effort != effort:
            raise ValueError("Expected a matching Terra client")
        answer = "".join([chunk async for chunk in terra.stream([Message("user", prompt)])]).strip()
        usage.update(token_counts(terra.timing))
        return answer
    if model in FIREWORKS_BY_ID:
        provider = FireworksPlanner(model=FIREWORKS_BY_ID[model])
        url = f"{provider.base_url}/chat/completions"
        headers = provider.headers()
        request_model = provider.model
    else:
        url = GO_URL
        headers = {"x-opencode-session": session or str(uuid4())}
        request_model = model
    async with httpx.AsyncClient(timeout=40) as client:
        result = await client.post(
            url,
            headers=headers,
            json={
                "model": request_model,
                "reasoning_effort": effort,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        result.raise_for_status()
        reply = result.json()
        usage.update(api_usage(reply.get("usage") or {}))
        if reply["model"] != model or reply["choices"][0]["finish_reason"] != "stop":
            raise ValueError("Unexpected model or incomplete plan")
        return reply["choices"][0]["message"]["content"].strip()
