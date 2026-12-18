"""Direct Hyprland UNIX socket IPC for sub-millisecond queries, dispatches, and live events.

Talks directly to `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket.sock`
and `.socket2.sock` using stdlib `asyncio.open_unix_connection`, avoiding `hyprctl`
subprocess spawns on every poll, pointer move, or focus check.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncGenerator
from contextlib import suppress
from pathlib import Path
from typing import Any

SOCKET_TIMEOUT_S = 3.0


def socket_path(name: str = ".socket.sock") -> Path | None:
    """Return the active Hyprland UNIX socket path if running inside Hyprland, else None."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not sig or not xdg:
        return None
    path = Path(xdg) / "hypr" / sig / name
    return path if path.exists() else None


async def send_raw(payload: str, *, path: Path | None = None, timeout_s: float = SOCKET_TIMEOUT_S) -> str:
    """Send one IPC command over Hyprland's `.socket.sock` and return the UTF-8 response."""
    sock = path or socket_path(".socket.sock")
    if sock is None:
        raise OSError("Hyprland socket unavailable")
    async with asyncio.timeout(timeout_s):
        reader, writer = await asyncio.open_unix_connection(str(sock))
        try:
            writer.write(payload.encode("utf-8"))
            await writer.drain()
            data = await reader.read()
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
    return data.decode("utf-8", "replace").strip()


async def query_json(command: str, *, path: Path | None = None) -> Any:
    """Run a JSON Hyprland query (e.g. `activewindow`, `clients`, `cursorpos`, `activeworkspace`)."""
    raw = await send_raw(f"j/{command}", path=path)
    return json.loads(raw)


async def dispatch(action: str, *, path: Path | None = None) -> str:
    """Run a Hyprland dispatcher (equivalent to `hyprctl dispatch <action>`)."""
    reply = await send_raw(f"dispatch {action}", path=path)
    if reply and reply != "ok":
        raise RuntimeError(f"Hyprland dispatch failed: {reply}")
    return reply


async def watch_events(
    *,
    events: frozenset[str] = frozenset({"activewindow", "activewindowv2", "workspace", "openwindow", "closewindow"}),
    path: Path | None = None,
) -> AsyncGenerator[tuple[str, str], None]:
    """Stream real-time Hyprland compositor events from `.socket2.sock` as `(name, payload)`."""
    sock = path or socket_path(".socket2.sock")
    if sock is None:
        return
    reader, writer = await asyncio.open_unix_connection(str(sock))
    try:
        while raw := await reader.readline():
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if ">>" not in line:
                continue
            name, payload = line.split(">>", 1)
            if not events or name in events:
                yield name, payload
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
