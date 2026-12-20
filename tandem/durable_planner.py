"""Pi Durable worker with bounded visual context, native session forking, and fork continuation."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from pathlib import Path
from time import perf_counter
from typing import Any

from freefall.providers.base import Frame, ProviderError
from tandem.fireworks import FIREWORKS_MODELS
from tandem.pi_planner import PiRpcPlanner, RpcTransport, _image_content
from tandem.stream_planner import TurnMetrics, _clean_line

DEFAULT_IMAGE_HISTORY: int | None = None
HELPER_MODES = ("fork", "warm", "cold")
WORKER = Path(__file__).with_name("durable") / "worker.mjs"


def parse_image_history(value: str | int | None) -> int | None:
    """Parse an image history setting: 'all'/'unlimited'/None -> unlimited, else nonnegative int."""
    if value is None:
        return None
    if isinstance(value, int):
        if value < 0:
            raise ValueError("Image history must be nonnegative")
        return value
    cleaned = value.strip().lower()
    if cleaned in ("all", "unlimited", "none"):
        return None
    parsed = int(cleaned)
    if parsed < 0:
        raise ValueError("Image history must be nonnegative")
    return parsed


def _metrics_from_usage(metrics: TurnMetrics, record: dict[str, Any]) -> None:
    usage = record.get("usage") or {}
    if isinstance(usage, dict) and usage:
        cache_read = int(usage.get("cacheRead") or 0)
        inp = int(usage.get("input") or 0)
        metrics.cached_tokens = usage.get("cacheRead")
        metrics.input_tokens = inp + cache_read + int(usage.get("cacheWrite") or 0) if "input" in usage else None
        metrics.output_tokens = usage.get("output")
        metrics.reasoning_tokens = usage.get("reasoningTokens", usage.get("reasoning"))
    if "images" in record:
        metrics.images = int(record["images"])
    if record.get("workerId"):
        metrics.worker_id = str(record["workerId"])


class _MultiplexedTransport:
    """Multiplexes root streaming turns and concurrent Pi Durable forks over one `worker.mjs`."""

    def __init__(self, inner: RpcTransport) -> None:
        self._inner = inner
        self._send_lock = asyncio.Lock()
        self._root_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._fork_pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._closed = False

    def start_reader(self) -> None:
        if self._reader_task is None or self._reader_task.done():
            self._reader_task = asyncio.create_task(self._read_loop())

    async def start(self) -> None:
        await self._inner.start()
        self.start_reader()

    async def send(self, payload: dict[str, Any]) -> None:
        async with self._send_lock:
            await self._inner.send(payload)

    async def recv(self) -> dict[str, Any] | None:
        return await self._root_queue.get()

    def stderr_tail(self) -> str:
        return self._inner.stderr_tail()

    async def _read_loop(self) -> None:
        try:
            while True:
                record = await self._inner.recv()
                if record is None:
                    tail = self._inner.stderr_tail()
                    msg = "pi durable worker exited mid-request" + (f": {tail}" if tail else "")
                    self._fail_forks(ProviderError(msg))
                    self._root_queue.put_nowait(None)
                    break
                rec_type = record.get("type")
                if rec_type in ("fork_result", "fork_response"):
                    req_id = record.get("id")
                    fut = self._fork_pending.pop(req_id, None) if isinstance(req_id, str) else None
                    if fut is not None and not fut.done():
                        fut.set_result(record)
                else:
                    self._root_queue.put_nowait(record)
        except asyncio.CancelledError:
            self._fail_forks(asyncio.CancelledError())
            self._root_queue.put_nowait(None)
            raise
        except (ProviderError, OSError) as exc:
            self._fail_forks(ProviderError(f"pi durable read failed: {exc}"))
            self._root_queue.put_nowait(None)

    def _fail_forks(self, exc: BaseException) -> None:
        pending, self._fork_pending = self._fork_pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(exc)

    async def request_fork(
        self,
        payload: dict[str, Any],
        *,
        timeout_s: float,
        abort_on_cancel: bool = True,
    ) -> dict[str, Any]:
        req_id = str(payload["id"])
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._fork_pending[req_id] = fut
        try:
            await self.send(payload)
            async with asyncio.timeout(timeout_s):
                return await fut
        except TimeoutError as exc:
            self._fork_pending.pop(req_id, None)
            if abort_on_cancel:
                with suppress(ProviderError, OSError):
                    await self.send({"id": req_id, "type": "abort"})
            raise ProviderError(f"pi durable fork timed out after {timeout_s:.0f} s") from exc
        except asyncio.CancelledError:
            self._fork_pending.pop(req_id, None)
            if abort_on_cancel:
                with suppress(ProviderError, OSError):
                    await self.send({"id": req_id, "type": "abort"})
            raise
        except BaseException:
            self._fork_pending.pop(req_id, None)
            raise

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        reader, self._reader_task = self._reader_task, None
        if reader is not None and not reader.done():
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
        self._fail_forks(ProviderError("pi durable worker closed"))
        self._root_queue.put_nowait(None)
        await self._inner.close()


class DurableFork:
    """Addressable Pi Durable fork handle that can run turns and be adopted as the active session."""

    def __init__(
        self,
        planner: DurablePlanner,
        *,
        fork_id: str | None = None,
        at: int | None = None,
        inherit_context: bool = True,
        system_prompt: str | None = None,
    ) -> None:
        self._planner = planner
        self.fork_id: str = fork_id or planner._next_fork_id()
        self._at = at
        self._inherit_context = inherit_context
        self._system_prompt = system_prompt
        self.adopted = False
        self.closed = False
        self.last_metrics = TurnMetrics()

    async def ask(
        self,
        text: str,
        *,
        frame: Frame | None = None,
        preserve_images: bool = True,
    ) -> str:
        """Run one turn on this fork while retaining its conversation state."""
        if self.adopted or self.closed:
            raise ProviderError("Cannot ask on an adopted or closed fork")
        reply, metrics, fork_id = await self._planner.fork_turn(
            text,
            fork_id=self.fork_id,
            frame=frame,
            system_prompt=self._system_prompt,
            inherit_context=self._inherit_context,
            keep=True,
            at=self._at,
            preserve_images=preserve_images,
        )
        self.fork_id = fork_id
        self._at = None
        self.last_metrics = metrics
        return reply

    async def adopt(self, *, instructions: str | None = None) -> dict[str, Any]:
        """Promote this fork to become the parent planner's active conversation."""
        if self.closed:
            raise ProviderError("Cannot adopt a closed fork")
        result = await self._planner.adopt_fork(self.fork_id, instructions=instructions)
        self.adopted = True
        return result

    async def close(self) -> None:
        if self.closed or self.adopted:
            return
        self.closed = True
        await self._planner.release_fork(self.fork_id)

    async def __aenter__(self) -> DurableFork:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()


class _ForkedAssistant:
    """Read-only subagent running inside the parent planner's Pi Durable `Harness`."""

    def __init__(self, planner: DurablePlanner, *, inherit_context: bool) -> None:
        self._planner = planner
        self._inherit_context = inherit_context
        self.name = planner.name
        self.supports_images = planner.supports_images
        self.last_metrics = TurnMetrics()

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        del extra_frames
        if self._inherit_context and self._planner._transport is not None:
            # Keep the parent's system instructions unchanged so the provider's prompt cache hits.
            framed = (
                f"[Read-only subagent fork. {system_prompt} "
                "Ignore the parent's desktop-command format and answer ONLY the question below in plain text.]\n"
                f"{text}"
            )
            reply, metrics, _ = await self._planner.fork_turn(
                framed,
                frame=frame,
                system_prompt=None,
                inherit_context=True,
                keep=False,
            )
        else:
            reply, metrics, _ = await self._planner.fork_turn(
                text,
                frame=frame,
                system_prompt=system_prompt,
                inherit_context=False,
                keep=False,
            )
        self.last_metrics = metrics
        for raw_line in reply.replace("\r", "\n").split("\n"):
            cleaned = _clean_line(raw_line)
            if cleaned is not None:
                yield cleaned

    async def close(self) -> None:
        return None


class DurablePlanner(PiRpcPlanner):
    def __init__(
        self,
        provider: str,
        model: str,
        *,
        cwd: str | None,
        image_history: int | None = DEFAULT_IMAGE_HISTORY,
        thinking: str = "low",
        helper_mode: str = "fork",
        compaction: dict[str, Any] | None = None,
        transport_factory: Callable[[list[str], str | None], RpcTransport] | None = None,
        turn_timeout_s: float = 45.0,
    ) -> None:
        if image_history is not None and image_history < 0:
            raise ValueError("Image history must be nonnegative or None")
        if provider not in ("go", "fireworks", "openai"):
            raise ValueError("Unsupported provider")
        if provider != "openai" and thinking not in ("low", "medium", "high", "max"):
            raise ValueError("DeepSeek requires low reasoning or higher")
        if helper_mode not in HELPER_MODES:
            raise ValueError(f"Unsupported helper_mode: {helper_mode}")
        super().__init__(
            model=model,
            thinking=thinking,
            cwd=cwd,
            transport_factory=transport_factory,
            turn_timeout_s=turn_timeout_s,
            max_thread_turns=None,
            max_thread_tokens=None,
        )
        self.provider = provider
        self.rate_route = {
            ("openai", "gpt-6.1-terra"): "pi",
            ("go", "deepseek-v4.1-flash"): "go",
            ("go", "deepseek-v4.1-flash-fast"): "go-fast",
            **{("fireworks", model_id): route for route, model_id in FIREWORKS_MODELS.items()},
        }.get((provider, model))
        self.name = f"pi-durable:{provider}/{model}"
        self.image_history = image_history
        self.supports_images = image_history is None or image_history > 0
        self.helper_mode = helper_mode
        self.compaction = dict(compaction) if compaction is not None else None
        self._fork_seq: int = 0
        self._start_lock = asyncio.Lock()
        self._active_frame_jpeg: bytes | None = None
        self._last_frame_password: bool = False

    def _next_fork_id(self) -> str:
        self._fork_seq += 1
        return f"fork-{self._fork_seq}"

    async def warm(self) -> None:
        if not shutil.which("node") or not (WORKER.parent / "node_modules/@earendil-works/pi-durable").is_dir():
            raise ProviderError("Install Node and run npm ci --prefix tandem/durable")

    def _argv(self, system_prompt: str) -> list[str]:
        limit_arg = "all" if self.image_history is None else str(self.image_history)
        argv = ["node", str(WORKER), self.provider, self.model, self.thinking, limit_arg, system_prompt]
        if self.compaction is not None:
            argv.append(json.dumps(self.compaction, separators=(",", ":")))
        return argv

    def _extra_prompt_fields(self, frame: Frame | None) -> dict[str, Any]:
        has_frame = bool(self.supports_images and frame is not None and frame.jpeg and not frame.meta.get("password"))
        return {"hasFrame": has_frame}

    async def _ensure_transport(self, system_prompt: str) -> tuple[RpcTransport, bool]:
        async with self._start_lock:
            transport, rotated = await super()._ensure_transport(system_prompt)
            if not isinstance(transport, _MultiplexedTransport):
                mux = _MultiplexedTransport(transport)
                mux.start_reader()
                self._transport = mux
                transport = mux
            return transport, rotated

    async def _ensure_mux(self, system_prompt: str = "") -> _MultiplexedTransport:
        if isinstance(self._transport, _MultiplexedTransport) and not self._transport._closed and not self._rotate():
            return self._transport
        transport, _ = await self._ensure_transport(system_prompt or self._system_prompt)
        assert isinstance(transport, _MultiplexedTransport)
        return transport

    async def close(self) -> None:
        await super().close()

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        self._last_frame_password = bool(frame is not None and frame.meta.get("password"))
        self._active_frame_jpeg = (
            frame.jpeg
            if self.supports_images and frame is not None and frame.jpeg and not self._last_frame_password
            else None
        )
        try:
            async for line in super().stream_turn(
                text,
                system_prompt=system_prompt,
                frame=frame,
                extra_frames=extra_frames,
            ):
                yield line
        finally:
            self._active_frame_jpeg = None

    async def fork_turn(
        self,
        text: str,
        *,
        fork_id: str | None = None,
        frame: Frame | None = None,
        system_prompt: str | None = None,
        inherit_context: bool = True,
        keep: bool = False,
        at: int | None = None,
        preserve_images: bool = False,
    ) -> tuple[str, TurnMetrics, str]:
        """Run one turn on a Pi Durable fork (or isolated conversation) inside the root worker."""
        mux = await self._ensure_mux(system_prompt or self._system_prompt)
        images: list[dict[str, str]] = []
        has_frame = False
        sent_image = False
        if self.supports_images and frame is not None and frame.jpeg and not frame.meta.get("password"):
            has_frame = True
            # When forking mid-stream with the same frame the active turn already submitted,
            # reuse the inherited frame instead of duplicating the image payload.
            if not (inherit_context and self._active_frame_jpeg is not None and frame.jpeg == self._active_frame_jpeg):
                images.append(_image_content(frame))
                sent_image = True
        elif (
            preserve_images
            and inherit_context
            and self.supports_images
            and frame is None
            and not self._last_frame_password
        ):
            # Keep the parent's existing visual prefix untouched so speculative forks hit prompt cache.
            has_frame = True

        self._fork_seq += 1
        req_id = f"fk-{self._fork_seq}"
        resolved_fork_id = fork_id or f"fork-{self._fork_seq}"
        image_limit: int | str = ("all" if self.image_history is None else self.image_history) if has_frame else 0
        payload: dict[str, Any] = {
            "id": req_id,
            "type": "fork_turn",
            "forkId": resolved_fork_id,
            "message": text,
            "inheritContext": inherit_context,
            "keep": keep,
            "hasFrame": has_frame,
            "imageLimit": image_limit,
        }
        if images:
            payload["images"] = images
        if system_prompt is not None:
            payload["systemPrompt"] = system_prompt
        if at is not None:
            payload["at"] = at

        metrics = TurnMetrics(sent_image=sent_image, images=len(images))
        started_at = perf_counter()
        try:
            record = await mux.request_fork(payload, timeout_s=self.turn_timeout_s, abort_on_cancel=True)
        finally:
            metrics.turn_ms = round((perf_counter() - started_at) * 1000)

        _metrics_from_usage(metrics, record)
        if not record.get("ok"):
            err = str(record.get("error") or "fork turn failed")
            raise ProviderError(f"pi durable fork error: {err[:200]}")
        return str(record.get("text") or ""), metrics, str(record.get("forkId") or resolved_fork_id)

    async def adopt_fork(self, fork_id: str, *, instructions: str | None = None) -> dict[str, Any]:
        """Promote a kept Pi Durable fork to become the active conversation for subsequent turns."""
        if not isinstance(self._transport, _MultiplexedTransport) or self._transport._closed:
            raise ProviderError("No active pi durable worker for adopt_fork")
        self._fork_seq += 1
        req_id = f"adopt-{self._fork_seq}"
        payload: dict[str, Any] = {"id": req_id, "type": "adopt_fork", "forkId": fork_id}
        if instructions is not None:
            payload["instructions"] = instructions
        record = await self._transport.request_fork(payload, timeout_s=self.turn_timeout_s, abort_on_cancel=False)
        if not record.get("success"):
            err = str(record.get("error") or "adopt_fork failed")
            raise ProviderError(f"pi durable adopt_fork error: {err[:200]}")
        self._last_image_jpeg = None
        self._active_frame_jpeg = None
        self._turns = max(self._turns, 1)
        return record

    async def release_fork(self, fork_id: str) -> None:
        """Abort and discard an unused kept Pi Durable fork."""
        if not isinstance(self._transport, _MultiplexedTransport) or self._transport._closed:
            return
        self._fork_seq += 1
        req_id = f"rel-{self._fork_seq}"
        with suppress(ProviderError, OSError, asyncio.CancelledError):
            await self._transport.request_fork(
                {"id": req_id, "type": "release_fork", "forkId": fork_id},
                timeout_s=5.0,
                abort_on_cancel=False,
            )

    def branch(
        self,
        *,
        fork_id: str | None = None,
        at: int | None = None,
        inherit_context: bool = True,
        system_prompt: str | None = None,
    ) -> DurableFork:
        """Create a managed Pi Durable fork handle that can be queried and adopted."""
        return DurableFork(
            self,
            fork_id=fork_id,
            at=at,
            inherit_context=inherit_context,
            system_prompt=system_prompt,
        )

    async def finish_before_replan(self, stream: AsyncGenerator[str, None]) -> None:
        """Let Pi commit the turn and usage without executing the remaining lines."""
        async for _ in stream:
            pass

    def assistant(self) -> _ForkedAssistant | DurablePlanner:
        """Read-only subagent on the same provider, without desktop authority."""
        if self.helper_mode == "fork":
            return _ForkedAssistant(self, inherit_context=True)
        if self.helper_mode == "warm":
            return _ForkedAssistant(self, inherit_context=False)
        return DurablePlanner(
            self.provider,
            self.model,
            cwd=self.cwd,
            thinking=self.thinking,
            image_history=int(self.supports_images),
            helper_mode="cold",
            turn_timeout_s=self.turn_timeout_s,
        )
