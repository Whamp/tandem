"""Async Python client for the persistent Rust `tandem-capture` Wayland daemon."""

from __future__ import annotations

import asyncio
import os
import shutil
from contextlib import suppress
from pathlib import Path

_DEFAULT_TIMEOUT_S = 2.0
_REPO_BINARY = Path(__file__).resolve().parent / "capture_daemon" / "target" / "release" / "tandem-capture"


def find_binary(explicit: Path | str | None = None) -> Path | None:
    """Locate the compiled `tandem-capture` binary if installed."""
    if explicit is not None:
        candidate = Path(explicit)
        return candidate if candidate.is_file() and os.access(candidate, os.X_OK) else None
    env_bin = os.environ.get("TANDEM_CAPTURE_BIN")
    if env_bin:
        candidate = Path(env_bin)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    if _REPO_BINARY.is_file() and os.access(_REPO_BINARY, os.X_OK):
        return _REPO_BINARY
    found = shutil.which("tandem-capture")
    return Path(found) if found else None


class CaptureClient:
    """Manages one persistent `tandem-capture` subprocess over line-framed stdio.

    Protocol:
      Request:  ``capture <x> <y> <w> <h> <max_dim> <pointer:0|1>\\n``
      Response: ``OK <out_w> <out_h> <jpeg_len>\\n<raw jpeg bytes>`` or ``ERR <msg>\\n``
    """

    def __init__(
        self,
        binary: Path | str | None = None,
        *,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        require_wayland: bool | None = None,
    ) -> None:
        self._explicit_binary = binary
        self.timeout_s = timeout_s
        # If caller explicitly passed a test/mock binary, don't require WAYLAND_DISPLAY.
        self._require_wayland = (binary is None) if require_wayland is None else require_wayland
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()

    def available(self) -> bool:
        """Return True when the capture daemon binary can be launched in this environment."""
        if os.environ.get("TANDEM_DISABLE_CAPTURE_DAEMON", "").lower() in {"1", "true", "yes"}:
            return False
        if self._require_wayland and not os.environ.get("WAYLAND_DISPLAY"):
            return False
        return find_binary(self._explicit_binary) is not None

    def _is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        if self._is_running():
            assert self._proc is not None
            return self._proc
        binary = find_binary(self._explicit_binary)
        if binary is None:
            raise RuntimeError("tandem-capture binary not found")
        proc = await asyncio.create_subprocess_exec(
            str(binary),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._proc = proc
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(b"ping\n")
            await proc.stdin.drain()
            pong = await asyncio.wait_for(proc.stdout.readline(), timeout=self.timeout_s)
            if pong.decode("utf-8", errors="replace").strip() != "PONG":
                raise RuntimeError(f"tandem-capture handshake failed: {pong!r}")
        except BaseException:
            await self._terminate_locked()
            raise
        return proc

    async def _terminate_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.returncode is None:
            if proc.stdin is not None:
                with suppress(OSError, BrokenPipeError):
                    proc.stdin.write(b"quit\n")
                    await proc.stdin.drain()
                    proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=0.5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    proc.kill()
                with suppress(ProcessLookupError):
                    await proc.wait()

    async def _capture_once(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        max_dim: int,
        pointer: bool,
    ) -> tuple[bytes, tuple[int, int]]:
        proc = await self._ensure_started()
        assert proc.stdin is not None and proc.stdout is not None
        req = f"capture {x} {y} {width} {height} {max_dim} {1 if pointer else 0}\n"
        proc.stdin.write(req.encode("ascii"))
        await proc.stdin.drain()
        header_raw = await asyncio.wait_for(proc.stdout.readline(), timeout=self.timeout_s)
        if not header_raw:
            raise ConnectionResetError("tandem-capture closed stdout")
        header = header_raw.decode("utf-8", errors="replace").strip()
        if header.startswith("ERR "):
            raise RuntimeError(header[4:])
        if not header.startswith("OK "):
            raise RuntimeError(f"unexpected tandem-capture response: {header!r}")
        parts = header.split()
        if len(parts) != 4:
            raise RuntimeError(f"malformed tandem-capture header: {header!r}")
        out_w, out_h, nbytes = int(parts[1]), int(parts[2]), int(parts[3])
        if out_w <= 0 or out_h <= 0 or nbytes <= 0:
            raise RuntimeError(f"invalid tandem-capture dimensions: {header!r}")
        jpeg = await asyncio.wait_for(proc.stdout.readexactly(nbytes), timeout=self.timeout_s)
        return jpeg, (out_w, out_h)

    async def capture(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        max_dim: int = 1280,
        pointer: bool = False,
    ) -> tuple[bytes, tuple[int, int]]:
        """Capture one region as JPEG bytes plus `(width, height)`, restarting once on pipe drop."""
        async with self._lock:
            try:
                return await self._capture_once(x, y, width, height, max_dim, pointer)
            except (
                BrokenPipeError,
                ConnectionResetError,
                EOFError,
                asyncio.IncompleteReadError,
                TimeoutError,
            ):
                await self._terminate_locked()
                return await self._capture_once(x, y, width, height, max_dim, pointer)

    async def close(self) -> None:
        """Stop the persistent daemon cleanly."""
        async with self._lock:
            await self._terminate_locked()


_DEFAULT_CLIENT: CaptureClient | None = None


def default_client() -> CaptureClient:
    """Return the process-wide shared `CaptureClient`."""
    global _DEFAULT_CLIENT
    if _DEFAULT_CLIENT is None:
        _DEFAULT_CLIENT = CaptureClient()
    return _DEFAULT_CLIENT


async def close_default_client() -> None:
    """Close the process-wide `CaptureClient` if it was started."""
    global _DEFAULT_CLIENT
    client = _DEFAULT_CLIENT
    _DEFAULT_CLIENT = None
    if client is not None:
        await client.close()
