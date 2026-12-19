"""Persistent, prompt-cached, line-streaming planner sessions.

Maintains one locked-down Codex app-server thread across ticks of the
continuous loop so prompt caching stays hot (90%+ cache hits), unchanged
screenshots are elided, and command lines stream out token-by-token as soon as
each newline completes instead of waiting for a monolithic tool call.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Protocol

from freefall.providers import chatgpt
from freefall.providers.base import Frame, Message, Provider, ProviderError

ALLOWED_TEXT_ITEMS = frozenset({"userMessage", "agentMessage", "reasoning", "plan", "contextCompaction"})
DEFAULT_MAX_THREAD_TURNS = 24
DEFAULT_MAX_THREAD_TOKENS = 55_000


@dataclass
class TurnMetrics:
    """Timing and cache telemetry for one planner turn."""

    first_token_ms: int | None = None
    first_line_ms: int | None = None
    turn_ms: int = 0
    cached_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    images: int = 0
    sent_image: bool = False
    thread_turns: int = 0
    thread_rotated: bool = False


class LoopPlanner(Protocol):
    """Minimal seam for a multi-turn, line-streaming continuous planner."""

    name: str
    supports_images: bool
    last_metrics: TurnMetrics

    @property
    def has_thread(self) -> bool:
        """True when a live cached thread/history will be reused on the next turn."""
        ...

    async def warm(self) -> None:
        """Warm underlying transport/process before the first user turn."""
        ...

    def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        """Yield command lines incrementally as they stream from the model."""
        ...

    async def interrupt(self) -> None:
        """Interrupt any currently active model turn immediately."""
        ...

    def reset(self) -> None:
        """Drop thread/conversation state so the next turn starts fresh."""
        ...


def _clean_line(raw: str) -> str | None:
    line = raw.strip()
    if not line or line.startswith("```"):
        return None
    return line


class PersistentTerraSession:
    """One locked-down, persistent Codex app-server thread streaming plain lines."""

    supports_images = True

    def __init__(
        self,
        model: str = "gpt-6.1-terra",
        *,
        codex_bin: str | None = None,
        workdir: str | None = None,
        effort: str = "low",
        service_tier: str | None = "fast",
        argv: list[str] | None = None,
        transport_factory: Callable[[list[str], str | None], chatgpt.Transport] | None = None,
        turn_timeout_s: float = 45.0,
        max_thread_turns: int = DEFAULT_MAX_THREAD_TURNS,
        max_thread_tokens: int = DEFAULT_MAX_THREAD_TOKENS,
    ) -> None:
        self.model = model
        self.name = f"chatgpt:{model or 'default'}"
        self.codex_bin = codex_bin
        self.workdir = workdir
        self.effort = effort
        self.service_tier = service_tier
        self._argv = argv
        self._factory = transport_factory
        self.turn_timeout_s = turn_timeout_s
        self.max_thread_turns = max_thread_turns
        self.max_thread_tokens = max_thread_tokens

        self._thread_id: str | None = None
        self._thread_prompt: str = ""
        self._active_turn_id: str = ""
        self._interrupt_sent = False
        self._thread_turns: int = 0
        self._last_input_tokens: int = 0
        self._last_image_jpeg: bytes | None = None
        self.last_metrics = TurnMetrics()

    def _launch(self) -> list[str]:
        if self._argv is None:
            if not self.codex_bin:
                raise ProviderError(chatgpt.ownership_issue() or chatgpt.INSTALL_HINT)
            self._argv = chatgpt.launch_argv(self.codex_bin)
        return self._argv

    async def _client(self) -> chatgpt.CodexClient:
        argv = await asyncio.to_thread(self._launch) if self._argv is None else self._argv
        if self.workdir:
            Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        client = await chatgpt.shared_client(argv, self.workdir, self._factory)
        if not client.account:
            raise ProviderError(f"the Codex CLI is not signed in. {chatgpt.SIGN_IN_HINT}")
        return client

    async def warm(self) -> None:
        """Start the shared Codex app-server without sending any screen data."""
        await self._client()

    @property
    def has_thread(self) -> bool:
        return (
            self._thread_id is not None
            and self._thread_turns < self.max_thread_turns
            and self._last_input_tokens < self.max_thread_tokens
        )

    def reset(self) -> None:
        """Discard the cached thread handle so the next turn opens a fresh thread."""
        self._thread_id = None
        self._thread_prompt = ""
        self._active_turn_id = ""
        self._thread_turns = 0
        self._last_input_tokens = 0
        self._last_image_jpeg = None

    def _thread_params(self, instructions: str) -> dict[str, Any]:
        params: dict[str, Any] = {
            "baseInstructions": instructions,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "ephemeral": True,
            "dynamicTools": [],
            "config": {"web_search": "disabled"},
            "serviceName": "tandem",
        }
        if self.workdir:
            params["cwd"] = self.workdir
        if self.model:
            params["model"] = self.model
        if self.service_tier:
            params["serviceTier"] = self.service_tier
        return params

    async def _ensure_thread(self, client: chatgpt.CodexClient, system_prompt: str) -> tuple[str, bool]:
        needs_new = (
            self._thread_id is None
            or self._thread_prompt != system_prompt
            or self._thread_turns >= self.max_thread_turns
            or self._last_input_tokens >= self.max_thread_tokens
        )
        if not needs_new and self._thread_id is not None:
            return self._thread_id, False

        started = await client.request("thread/start", self._thread_params(system_prompt))
        thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not thread_id:
            raise ProviderError("Codex thread/start returned no thread id")
        rotated = self._thread_id is not None
        self._thread_id = thread_id
        self._thread_prompt = system_prompt
        self._thread_turns = 0
        self._last_input_tokens = 0
        self._last_image_jpeg = None
        return thread_id, rotated

    async def interrupt(self) -> None:
        """Interrupt any currently running turn on the persistent thread."""
        thread_id = self._thread_id
        turn_id = self._active_turn_id
        if not thread_id or not turn_id or self._interrupt_sent:
            return
        try:
            client = await self._client()
            if not client.closed:
                await client.request(
                    "turn/interrupt",
                    {"threadId": thread_id, "turnId": turn_id},
                    timeout=5,
                )
                self._interrupt_sent = True
        except (ProviderError, OSError, TimeoutError):
            pass

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        """Run one turn on the persistent thread and yield each command line on newline."""
        client = await self._client()
        thread_id, rotated = await self._ensure_thread(client, system_prompt)

        items: list[dict[str, Any]] = []
        sent_image = False
        if self._thread_turns == 0 and extra_frames:
            for prev in extra_frames:
                if prev.jpeg and not prev.meta.get("password"):
                    items.append({"type": "image", "url": prev.data_url()})
        if frame is not None and frame.jpeg and not frame.meta.get("password") and frame.jpeg != self._last_image_jpeg:
            items.append({"type": "image", "url": frame.data_url()})
            self._last_image_jpeg = frame.jpeg
            sent_image = True
        items.append({"type": "text", "text": text, "text_elements": []})

        metrics = TurnMetrics(sent_image=sent_image, images=len(items) - 1, thread_rotated=rotated)
        self.last_metrics = metrics
        started_at = perf_counter()

        queue = client.subscribe(thread_id)
        turn_id = ""
        finished = False
        buf = ""
        try:
            turn_params: dict[str, Any] = {"threadId": thread_id, "input": items}
            if self.effort:
                turn_params["effort"] = self.effort
            if self.service_tier:
                turn_params["serviceTier"] = self.service_tier
            turn = await client.request("turn/start", turn_params)
            turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
            self._active_turn_id = turn_id
            self._interrupt_sent = False

            deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
            while True:
                if deadline - asyncio.get_running_loop().time() <= 0:
                    raise TimeoutError
                async with asyncio.timeout_at(deadline):
                    msg = await queue.get()
                if msg is None:
                    self.reset()
                    raise ProviderError(
                        "the Codex CLI stopped mid-turn"
                        + (f": {client.t.stderr_tail()}" if client.t.stderr_tail() else "")
                    )
                method = msg.get("method")
                params = msg.get("params") or {}
                if "id" in msg:
                    await chatgpt.ChatGPTProvider._deny(client, msg)
                    self.reset()
                    raise ProviderError(
                        f"Codex asked for {method or 'a tool'}, which Tandem does not allow; the turn was stopped"
                    )
                if method == "item/started":
                    kind = (params.get("item") or {}).get("type")
                    if kind not in ALLOWED_TEXT_ITEMS:
                        self.reset()
                        raise ProviderError(
                            f"Codex started a {kind} step, which Tandem does not allow; the turn was stopped"
                        )
                elif method == "item/agentMessage/delta":
                    chunk = str(params.get("delta") or "")
                    if not chunk:
                        continue
                    if metrics.first_token_ms is None:
                        metrics.first_token_ms = round((perf_counter() - started_at) * 1000)
                    buf += chunk.replace("\r", "\n")
                    while "\n" in buf:
                        raw_line, buf = buf.split("\n", 1)
                        cleaned = _clean_line(raw_line)
                        if cleaned is not None:
                            if metrics.first_line_ms is None:
                                metrics.first_line_ms = round((perf_counter() - started_at) * 1000)
                            yield cleaned
                elif method == "thread/tokenUsage/updated":
                    last = (params.get("tokenUsage") or {}).get("last") or {}
                    metrics.cached_tokens = last.get("cachedInputTokens")
                    metrics.input_tokens = last.get("inputTokens")
                    metrics.output_tokens = last.get("outputTokens")
                    metrics.reasoning_tokens = last.get("reasoningOutputTokens")
                elif method == "error" and not params.get("willRetry"):
                    err = params.get("error") or {}
                    self.reset()
                    raise ProviderError(f"Codex error: {str(err.get('message') or 'unknown')[:200]}")
                elif method == "error":
                    buf = ""
                elif method == "turn/completed":
                    finished = True
                    t = params.get("turn") or {}
                    if t.get("status") == "failed":
                        err = t.get("error") or {}
                        self.reset()
                        raise ProviderError(f"Codex turn failed: {str(err.get('message') or 'unknown')[:200]}")
                    break

            trailing = _clean_line(buf)
            if trailing is not None:
                if metrics.first_line_ms is None:
                    metrics.first_line_ms = round((perf_counter() - started_at) * 1000)
                yield trailing
        except TimeoutError as exc:
            self.reset()
            raise ProviderError(f"the Codex turn took longer than {self.turn_timeout_s:.0f} s") from exc
        finally:
            # The loop can close a stream on a change of focus. Count
            # those consumed turns toward the same rotation limits.
            if self._thread_id == thread_id and (finished or metrics.first_line_ms is not None):
                self._thread_turns += 1
                self._last_input_tokens = metrics.input_tokens or 0
                metrics.thread_turns = self._thread_turns
            self._active_turn_id = ""
            metrics.turn_ms = round((perf_counter() - started_at) * 1000)
            client.unsubscribe(thread_id)
            if turn_id and not finished and not self._interrupt_sent and not client.closed:
                try:
                    task = asyncio.ensure_future(
                        client.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=5)
                    )
                    task.add_done_callback(lambda t: t.cancelled() or t.exception())
                except RuntimeError:
                    pass


class StatelessStreamPlanner:
    """Adapts any stateless Freefall Provider (e.g. GoPlanner, FakeProvider) to LoopPlanner."""

    def __init__(self, provider: Provider, *, max_history_turns: int = 12) -> None:
        self.provider = provider
        self.name = provider.name
        self.supports_images = bool(getattr(provider, "supports_images", False))
        self.max_history_turns = max_history_turns
        self._history: list[Message] = []
        self._turns: int = 0
        self.last_metrics = TurnMetrics()

    async def warm(self) -> None:
        warm = getattr(self.provider, "warm", None)
        if callable(warm):
            await warm()

    async def interrupt(self) -> None:
        return None

    @property
    def has_thread(self) -> bool:
        return bool(self._history) and self._turns < self.max_history_turns

    def reset(self) -> None:
        self._history.clear()
        self._turns = 0

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        if not self.has_thread:
            self.reset()
        sent_image = False
        images_list: list[Frame] = []
        if self.supports_images:
            if not self._history and extra_frames:
                images_list.extend(prev for prev in extra_frames if prev.jpeg and not prev.meta.get("password"))
            if frame is not None and frame.jpeg and not frame.meta.get("password"):
                images_list.append(frame)
                sent_image = True
        images = tuple(images_list)

        self._history.append(Message("user", text))

        messages = [Message("system", system_prompt), *self._history]
        metrics = TurnMetrics(sent_image=sent_image, images=len(images))
        old_timing = getattr(self.provider, "timing", None)
        self.last_metrics = metrics
        started_at = perf_counter()
        buf = ""
        emitted: list[str] = []
        try:
            # The provider counts reasoning against this limit. Leave room for a
            # command after a longer multi-turn decision on a text-only model.
            async for piece in self.provider.stream(
                messages, images=images, max_tokens=400 if self.supports_images else 1024
            ):
                chunk = str(piece)
                if not chunk:
                    continue
                if metrics.first_token_ms is None:
                    metrics.first_token_ms = round((perf_counter() - started_at) * 1000)
                buf += chunk.replace("\r", "\n")
                while "\n" in buf:
                    raw_line, buf = buf.split("\n", 1)
                    cleaned = _clean_line(raw_line)
                    if cleaned is not None:
                        if metrics.first_line_ms is None:
                            metrics.first_line_ms = round((perf_counter() - started_at) * 1000)
                        emitted.append(cleaned)
                        yield cleaned
            trailing = _clean_line(buf)
            if trailing is not None:
                if metrics.first_line_ms is None:
                    metrics.first_line_ms = round((perf_counter() - started_at) * 1000)
                emitted.append(trailing)
                yield trailing
        finally:
            # A focus change or interruption closes the stream. Keep only the
            # lines actually handed to the loop, never the unconsumed suffix.
            if emitted:
                self._turns += 1
                metrics.thread_turns = self._turns
                self._history.append(Message("assistant", "\n".join(emitted)))
            timing = getattr(self.provider, "timing", None)
            if timing is not None and timing is not old_timing:
                metrics.input_tokens = timing.input_tokens
                metrics.output_tokens = timing.output_tokens
                metrics.cached_tokens = timing.cached_tokens
                metrics.reasoning_tokens = timing.reasoning_tokens
            metrics.turn_ms = round((perf_counter() - started_at) * 1000)
