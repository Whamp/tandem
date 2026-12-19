"""Offline tests for direct Hyprland UNIX socket IPC and the persistent Rust capture client."""

from __future__ import annotations

import asyncio
import io
import json
import os
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from tandem import capture, hyprland, omarchy, screen


def _make_jpeg_bytes(color: str = "navy", size: tuple[int, int] = (64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture
def fake_hypr_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Keep AF_UNIX socket paths short (< 104 bytes on macOS, < 108 bytes on Linux).
    with tempfile.TemporaryDirectory(prefix="tnd-h-") as td:
        root = Path(td)
        sig = "test-sig-123"
        sock_dir = root / "hypr" / sig
        sock_dir.mkdir(parents=True)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
        monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", sig)
        yield sock_dir


def test_hyprland_socket_query_and_dispatch(fake_hypr_env: Path) -> None:
    received: list[str] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raw = (await reader.read(4096)).decode("utf-8")
        received.append(raw)
        if raw == "j/activewindow":
            writer.write(json.dumps({"address": "0xabc", "class": "chromium", "title": "Docs"}).encode())
        elif raw == "dispatch focuswindow address:0xabc":
            writer.write(b"ok")
        else:
            writer.write(b"Window not found")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def run() -> None:
        server = await asyncio.start_unix_server(handle, path=str(fake_hypr_env / ".socket.sock"))
        async with server:
            win = await hyprland.query_json("activewindow")
            assert win["class"] == "chromium"
            assert await hyprland.dispatch("focuswindow address:0xabc") == "ok"
            with pytest.raises(RuntimeError, match="Window not found"):
                await hyprland.dispatch("focuswindow address:0xbad")
            # omarchy.command routes hyprctl -j and hyprctl dispatch through the UNIX socket.
            raw_json = await omarchy.command("hyprctl", "-j", "activewindow")
            assert json.loads(raw_json)["address"] == "0xabc"
            assert await omarchy.command("hyprctl", "dispatch", "focuswindow", "address:0xabc") == "ok"

    asyncio.run(run())
    assert received[:3] == [
        "j/activewindow",
        "dispatch focuswindow address:0xabc",
        "dispatch focuswindow address:0xbad",
    ]


def test_hyprland_watch_events_filters_and_parses(fake_hypr_env: Path) -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        lines = [
            "ignored_event>>noise\n",
            "activewindow>>chromium,Google Calendar\n",
            "workspace>>2\n",
            "activewindowv2>>0xdef\n",
        ]
        writer.write("".join(lines).encode())
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def run() -> list[tuple[str, str]]:
        server = await asyncio.start_unix_server(handle, path=str(fake_hypr_env / ".socket2.sock"))
        got: list[tuple[str, str]] = []
        async with server:
            async for event in hyprland.watch_events():
                got.append(event)
        return got

    events = asyncio.run(run())
    assert events == [
        ("activewindow", "chromium,Google Calendar"),
        ("workspace", "2"),
        ("activewindowv2", "0xdef"),
    ]


def _write_fake_capture_daemon(path: Path, *, crash_on_first_capture: bool = False) -> None:
    jpg_hex = _make_jpeg_bytes("teal", (80, 60)).hex()
    marker = path.with_suffix(".crashed")
    script = f"""#!{sys.executable}
import pathlib, sys
jpg = bytes.fromhex({jpg_hex!r})
marker = pathlib.Path({str(marker)!r})
crash_first = {crash_on_first_capture!r}
out = sys.stdout.buffer
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    if line == "ping":
        out.write(b"PONG\\n")
        out.flush()
    elif line == "quit":
        break
    elif line.startswith("capture "):
        parts = line.split()
        if parts[1] == "-999":
            out.write(b"ERR region out of bounds\\n")
            out.flush()
            continue
        if crash_first and not marker.exists():
            marker.write_text("1")
            sys.exit(1)
        out.write(f"OK 80 60 {{len(jpg)}}\\n".encode())
        out.write(jpg)
        out.flush()
    else:
        out.write(b"ERR unknown\\n")
        out.flush()
"""
    path.write_text(script)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def test_capture_client_protocol_and_auto_restart(tmp_path: Path) -> None:
    helper = tmp_path / "fake-capture"
    _write_fake_capture_daemon(helper, crash_on_first_capture=True)

    async def run() -> None:
        client = capture.CaptureClient(binary=helper, timeout_s=2.0)
        assert client.available()
        try:
            # First capture crashes the daemon; CaptureClient transparently restarts and succeeds.
            data1, size1 = await client.capture(0, 0, 800, 600, max_dim=1024, pointer=False)
            assert size1 == (80, 60)
            assert data1.startswith(b"\xff\xd8")

            # Subsequent warm capture reuses the same persistent process.
            pid_before = client._proc.pid if client._proc else None
            data2, size2 = await client.capture(10, 20, 400, 300, max_dim=512, pointer=True)
            pid_after = client._proc.pid if client._proc else None
            assert size2 == (80, 60)
            assert data2 == data1
            assert pid_before is not None and pid_before == pid_after

            # Protocol ERR propagates cleanly without crashing the daemon.
            with pytest.raises(RuntimeError, match="region out of bounds"):
                await client.capture(-999, 0, 100, 100)
        finally:
            await client.close()

    asyncio.run(run())


def test_screen_screenshot_uses_daemon_and_falls_back_to_grim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = tmp_path / "fake-capture"
    _write_fake_capture_daemon(helper, crash_on_first_capture=False)
    grim_jpeg = _make_jpeg_bytes("crimson", (120, 90))
    window: dict[str, Any] = {"at": [0, 0], "size": [1200, 900]}

    async def run() -> None:
        client = capture.CaptureClient(binary=helper, timeout_s=2.0)
        monkeypatch.setattr(capture, "_DEFAULT_CLIENT", client)
        try:
            with patch.object(screen, "command_bytes", AsyncMock(return_value=grim_jpeg)) as grim_mock:
                data, size = await screen.screenshot(window, max_dim=1024)
                assert size == (80, 60)
                assert data.startswith(b"\xff\xd8")
                grim_mock.assert_not_awaited()

                # When daemon returns an error, screenshot falls back seamlessly to grim.
                bad_window: dict[str, Any] = {"at": [-999, 0], "size": [1200, 900]}
                fb_data, fb_size = await screen.screenshot(bad_window, max_dim=1024)
                assert fb_size == (120, 90)
                assert fb_data == grim_jpeg
                grim_mock.assert_awaited_once()
        finally:
            await capture.close_default_client()

    asyncio.run(run())


def test_capture_client_disabled_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = tmp_path / "fake-capture"
    _write_fake_capture_daemon(helper)
    monkeypatch.setenv("TANDEM_DISABLE_CAPTURE_DAEMON", "1")
    client = capture.CaptureClient(binary=helper)
    assert not client.available()
    assert os.environ.get("TANDEM_DISABLE_CAPTURE_DAEMON") == "1"
