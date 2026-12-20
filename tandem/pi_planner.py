"""Persistent, line-streaming planner backed by `pi --mode rpc`.

Runs a single warm `pi` child process with `--no-tools`, `--no-extensions`,
`--no-skills`, `--no-context-files`, `--no-mcp`, `--thinking off` (configurable),
and Tandem's lean custom `--system-prompt`, avoiding Codex's ~9,000-token coding
prefix and supporting any ready `pi` model (e.g. `zai/glm-5.3-flash`,
`kimi-coding/kimi-k3.1-pro`, `openai/...`, or `deepseek/...`).
"""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from time import perf_counter
from typing import Any, Protocol

from freefall.providers.base import Frame, ProviderError
from tandem.stream_planner import TurnMetrics, _clean_line

DEFAULT_PI_MODEL = "zai/glm-5.3-flash"
DEFAULT_PI_THINKING = "off"
DEFAULT_MAX_TURNS = 24
DEFAULT_MAX_TOKENS = 55_000


class RpcTransport(Protocol):
    """Strict LF-framed JSONL transport seam for `pi --mode rpc`."""

    async def start(self) -> None: ...
    async def send(self, payload: dict[str, Any]) -> None: ...
    async def recv(self) -> dict[str, Any] | None: ...
    async def close(self) -> None: ...
    def stderr_tail(self) -> str: ...


class ProcessRpcTransport:
    """Runs `pi --mode rpc` over stdio using binary LF-only framing."""

    def __init__(self, argv: list[str], *, cwd: str | None = None) -> None:
        self.argv = argv
        self.cwd = cwd
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr: list[str] = []
        self._err_task: asyncio.Task[None] | None = None
        self._buf = bytearray()

    async def start(self) -> None:
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.argv,
                cwd=self.cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
        except OSError as exc:
            raise ProviderError(f"Could not start pi ({exc.strerror or exc})") from exc
        self._err_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        while raw := await self._proc.stderr.readline():
            self._stderr.append(raw.decode("utf-8", "replace").rstrip())
            if len(self._stderr) > 20:
                self._stderr = self._stderr[-20:]

    def stderr_tail(self) -> str:
        return " | ".join(self._stderr[-4:])[-400:]

    async def send(self, payload: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin or self._proc.stdin.is_closing():
            raise ProviderError("pi RPC process is not running")
        encoded = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(encoded)
        try:
            await self._proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ProviderError("pi RPC closed stdin") from exc

    async def recv(self) -> dict[str, Any] | None:
        assert self._proc and self._proc.stdout
        # Split strictly on LF (0x0A) so Unicode U+2028/U+2029 inside JSON strings never split records.
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw = bytes(self._buf[:nl]).rstrip(b"\r")
                del self._buf[: nl + 1]
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    continue
                if isinstance(parsed, dict):
                    return parsed
                continue
            chunk = await self._proc.stdout.read(65536)
            if not chunk:
                return None
            self._buf.extend(chunk)

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.returncode is None:
            with suppress(OSError):
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
            try:
                async with asyncio.timeout(2.0):
                    await proc.wait()
            except (TimeoutError, ProcessLookupError, OSError):
                with suppress(ProcessLookupError):
                    proc.kill()
                    await proc.wait()
        if self._err_task is not None:
            self._err_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._err_task
            self._err_task = None


def find_pi() -> str | None:
    """Locate the installed `pi` executable."""
    return shutil.which("pi")


def _image_content(frame: Frame) -> dict[str, str]:
    return {
        "type": "image",
        "data": base64.b64encode(frame.jpeg).decode("ascii"),
        "mimeType": "image/jpeg",
    }


class PiRpcPlanner:
    """Persistent `pi --mode rpc` planner implementing Tandem's LoopPlanner seam."""

    supports_images = True
    image_history: int | None = None

    def __init__(
        self,
        model: str = DEFAULT_PI_MODEL,
        *,
        thinking: str = DEFAULT_PI_THINKING,
        pi_bin: str | None = None,
        cwd: str | None = None,
        transport_factory: Callable[[list[str], str | None], RpcTransport] | None = None,
        turn_timeout_s: float = 45.0,
        max_thread_turns: int | None = DEFAULT_MAX_TURNS,
        max_thread_tokens: int | None = DEFAULT_MAX_TOKENS,
    ) -> None:
        self.model = model
        self.thinking = thinking
        self.name = f"pi:{model}"
        self.pi_bin = pi_bin or find_pi()
        self.cwd = cwd
        self._factory = transport_factory
        self.turn_timeout_s = turn_timeout_s
        self.max_thread_turns = max_thread_turns
        self.max_thread_tokens = max_thread_tokens

        self._transport: RpcTransport | None = None
        self._system_prompt: str = ""
        self._reset = False
        self._turns: int = 0
        self._last_input_tokens: int = 0
        self._last_image_jpeg: bytes | None = None
        self._req_seq: int = 0
        self._streaming: bool = False
        self.last_metrics = TurnMetrics()

    @property
    def has_thread(self) -> bool:
        return self._transport is not None and self._turns > 0 and not self._rotate()

    def _rotate(self) -> bool:
        return (
            self._reset
            or (self.max_thread_turns is not None and self._turns >= self.max_thread_turns)
            or (self.max_thread_tokens is not None and self._last_input_tokens >= self.max_thread_tokens)
        )

    def _argv(self, system_prompt: str) -> list[str]:
        if not self.pi_bin:
            raise ProviderError("Could not find `pi` on PATH")
        return [
            self.pi_bin,
            "--mode",
            "rpc",
            "--no-session",
            "--no-tools",
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            "--no-context-files",
            "--no-mcp",
            "--thinking",
            self.thinking,
            "--model",
            self.model,
            "--system-prompt",
            system_prompt,
        ]

    async def warm(self) -> None:
        """Verify `pi` is available; the RPC process starts on first turn with the final system prompt."""
        if not self.pi_bin and self._factory is None:
            raise ProviderError("Could not find `pi` on PATH")

    async def close(self) -> None:
        """Shut down the persistent `pi` RPC child process cleanly."""
        transport, self._transport = self._transport, None
        self._streaming = False
        self._turns = 0
        self._last_input_tokens = 0
        self._last_image_jpeg = None
        if transport is not None:
            await transport.close()

    def reset(self) -> None:
        """Mark the current session for rotation on the next turn."""
        self._reset = True
        self._last_image_jpeg = None

    async def _ensure_transport(self, system_prompt: str) -> tuple[RpcTransport, bool]:
        needs_new = self._transport is None or self._system_prompt != system_prompt or self._rotate()
        if not needs_new and self._transport is not None:
            return self._transport, False

        rotated = self._transport is not None
        await self.close()
        argv = self._argv(system_prompt) if self._factory is None else ["pi", "--mode", "rpc", "--model", self.model]
        transport = (
            self._factory(argv, self.cwd) if self._factory is not None else ProcessRpcTransport(argv, cwd=self.cwd)
        )
        await transport.start()
        self._transport = transport
        self._reset = False
        self._system_prompt = system_prompt
        self._turns = 0
        self._last_input_tokens = 0
        self._last_image_jpeg = None
        return transport, rotated

    async def interrupt(self) -> None:
        """Send an `abort` command to the running `pi` RPC process."""
        transport = self._transport
        if transport is None or not self._streaming:
            return
        self._req_seq += 1
        with suppress(ProviderError, OSError):
            await transport.send({"id": f"abort-{self._req_seq}", "type": "abort"})

    def _extra_prompt_fields(self, frame: Frame | None) -> dict[str, Any]:
        del frame
        return {}

    async def stream_turn(
        self,
        text: str,
        *,
        system_prompt: str,
        frame: Frame | None = None,
        extra_frames: tuple[Frame, ...] = (),
    ) -> AsyncGenerator[str, None]:
        """Send one prompt over the persistent `pi --mode rpc` session and yield command lines."""
        transport, rotated = await self._ensure_transport(system_prompt)
        images: list[dict[str, str]] = []
        sent_image = False
        if not self.supports_images:
            frame, extra_frames = None, ()
        if self.image_history is not None:
            # Durable receives the current image even when unchanged and bounds the provider payload.
            self._last_image_jpeg = None
            if not frame or not frame.jpeg or frame.meta.get("password") or self.image_history <= 1:
                extra_frames = ()
            else:
                extra_frames = extra_frames[-(self.image_history - 1) :]
        if extra_frames and (self._turns == 0 or self.image_history is not None):
            for prev in extra_frames:
                if prev.jpeg and not prev.meta.get("password"):
                    images.append(_image_content(prev))
        if frame is not None and frame.jpeg and not frame.meta.get("password") and frame.jpeg != self._last_image_jpeg:
            images.append(_image_content(frame))
            self._last_image_jpeg = frame.jpeg
            sent_image = True

        self._req_seq += 1
        req_id = f"req-{self._req_seq}"
        payload: dict[str, Any] = {
            "id": req_id,
            "type": "prompt",
            "message": text,
            **self._extra_prompt_fields(frame),
        }
        if images:
            payload["images"] = images

        metrics = TurnMetrics(sent_image=sent_image, images=len(images), thread_rotated=rotated)
        self.last_metrics = metrics
        started_at = perf_counter()
        self._streaming = True
        finished = False
        buf = ""
        try:
            await transport.send(payload)
            deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    record = await transport.recv()
                if record is None:
                    await self.close()
                    tail = transport.stderr_tail()
                    raise ProviderError("pi RPC exited mid-turn" + (f": {tail}" if tail else ""))

                rec_type = record.get("type")
                if rec_type == "response" and record.get("id") == req_id:
                    if not record.get("success", False):
                        err = str(record.get("error") or "pi rejected prompt")
                        raise ProviderError(f"pi prompt failed: {err[:200]}")
                    metrics.worker_id = record.get("workerId")
                    disp = (record.get("data") or {}).get("disposition")
                    if disp == "handled":
                        finished = True
                        break
                    continue

                if rec_type == "message_update":
                    ev = record.get("assistantMessageEvent") or {}
                    if ev.get("type") == "text_delta":
                        chunk = str(ev.get("delta") or "")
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
                    continue

                if rec_type == "compaction_usage":
                    extra = record["usage"]
                    metrics.compaction = dict(
                        input_tokens=extra["input"] + extra["cacheRead"] + extra["cacheWrite"],
                        cached_tokens=extra["cacheRead"],
                        output_tokens=extra["output"],
                        reasoning_tokens=extra.get("reasoning"),
                    )
                    continue
                if rec_type == "message_end":
                    msg = record.get("message") or {}
                    usage = msg.get("usage") or {}
                    if isinstance(usage, dict) and usage:
                        cache_read = int(usage.get("cacheRead") or 0)
                        inp = int(usage.get("input") or 0)
                        metrics.cached_tokens = usage.get("cacheRead")
                        metrics.input_tokens = (
                            inp + cache_read + int(usage.get("cacheWrite") or 0) if "input" in usage else None
                        )
                        metrics.output_tokens = usage.get("output")
                        metrics.reasoning_tokens = usage.get("reasoningTokens", usage.get("reasoning"))
                        metrics.images = msg.get("images", metrics.images)
                    metrics.compaction_active = bool(msg.get("compactionActive", False))
                    metrics.compacted = bool(msg.get("compacted", False))
                    if msg.get("stopReason") == "error":
                        err = str(msg.get("errorMessage") or "unknown provider error")
                        await self.close()
                        raise ProviderError(f"pi model error: {err[:200]}")
                    continue

                if rec_type == "agent_settled":
                    finished = True
                    break

            trailing = _clean_line(buf)
            if trailing is not None:
                if metrics.first_line_ms is None:
                    metrics.first_line_ms = round((perf_counter() - started_at) * 1000)
                yield trailing
            self._turns += 1
            self._last_input_tokens = metrics.input_tokens or 0
            metrics.thread_turns = self._turns
        except TimeoutError as exc:
            await self.close()
            raise ProviderError(f"pi turn timed out after {self.turn_timeout_s:.0f} s") from exc
        finally:
            self._streaming = False
            metrics.turn_ms = round((perf_counter() - started_at) * 1000)
            if not finished and self._transport is not None:
                # Drain/abort cleanly so the persistent process stays synchronized for the next turn.
                self._req_seq += 1
                with suppress(ProviderError, OSError):
                    await self._transport.send({"id": f"abort-{self._req_seq}", "type": "abort"})
                try:
                    async with asyncio.timeout(2.0):
                        while True:
                            rec = await self._transport.recv()
                            if rec is None:
                                await self.close()
                                break
                            if rec.get("type") == "agent_settled" or (
                                rec.get("type") == "response" and rec.get("command") == "abort"
                            ):
                                break
                except (TimeoutError, ProviderError, OSError):
                    await self.close()
