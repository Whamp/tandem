"""Offline tests for PersistentMcpClient, FileTokenStorage, and T3 local HTTP MCP routing."""

from __future__ import annotations

import asyncio
import json
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import anyio
import mcp.types as mcp_types
import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.shared.message import SessionMessage
from pydantic import AnyUrl

from tandem import mcp_client, t3


def test_file_token_storage_roundtrip_and_permissions(tmp_path: Path) -> None:
    token_file = tmp_path / "t3-oauth.json"
    storage = mcp_client.FileTokenStorage(token_file)
    assert not storage.has_tokens()

    async def run() -> None:
        assert await storage.get_tokens() is None
        assert await storage.get_client_info() is None

        tokens = OAuthToken(access_token="tok-123", token_type="Bearer", refresh_token="ref-456")
        await storage.set_tokens(tokens)
        assert storage.has_tokens()
        mode = stat.S_IMODE(token_file.stat().st_mode)
        assert mode == 0o600

        loaded_tok = await storage.get_tokens()
        assert loaded_tok is not None
        assert loaded_tok.access_token == "tok-123"
        assert loaded_tok.refresh_token == "ref-456"

        client_info = OAuthClientInformationFull(
            client_id="cid-1",
            redirect_uris=[AnyUrl("http://127.0.0.1:9999/callback")],
        )
        await storage.set_client_info(client_info)
        loaded_info = await storage.get_client_info()
        assert loaded_info is not None
        assert loaded_info.client_id == "cid-1"

    asyncio.run(run())


def _fake_mcp_transport_factory(*, drop_on_call_number: int | None = None) -> tuple[Any, dict[str, int]]:
    stats = {"opens": 0, "calls": 0}

    @asynccontextmanager
    async def factory():
        stats["opens"] += 1
        c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage](32)
        s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)

        async def server_loop() -> None:
            async with c2s_recv, s2c_send:
                async for item in c2s_recv:
                    msg = item.message.root
                    if isinstance(msg, mcp_types.JSONRPCNotification):
                        continue
                    assert isinstance(msg, mcp_types.JSONRPCRequest)
                    req_id = msg.id
                    method = msg.method
                    params = msg.params or {}
                    if method == "initialize":
                        result = mcp_types.InitializeResult(
                            protocolVersion="2025-03-26",
                            capabilities=mcp_types.ServerCapabilities(tools=mcp_types.ToolsCapability()),
                            serverInfo=mcp_types.Implementation(name="fake-t3", version="0.1"),
                        ).model_dump(mode="json", by_alias=True, exclude_none=True)
                    elif method == "tools/list":
                        result = mcp_types.ListToolsResult(
                            tools=[
                                mcp_types.Tool(
                                    name="t3_thread_list",
                                    description="list",
                                    inputSchema={"type": "object"},
                                )
                            ]
                        ).model_dump(mode="json", by_alias=True, exclude_none=True)
                    elif method == "tools/call":
                        stats["calls"] += 1
                        if drop_on_call_number is not None and stats["calls"] == drop_on_call_number:
                            # Simulate sudden transport drop mid-call.
                            return
                        tool_name = params.get("name")
                        tool_args = params.get("arguments") or {}
                        if tool_name == "fail_tool":
                            result = mcp_types.CallToolResult(
                                content=[mcp_types.TextContent(type="text", text="bad args")],
                                isError=True,
                            ).model_dump(mode="json", by_alias=True, exclude_none=True)
                        else:
                            payload = {"tool": tool_name, "args": tool_args, "call": stats["calls"]}
                            result = mcp_types.CallToolResult(
                                content=[mcp_types.TextContent(type="text", text=json.dumps(payload))],
                                structuredContent=payload,
                                isError=False,
                            ).model_dump(mode="json", by_alias=True, exclude_none=True)
                    else:
                        result = {}
                    resp = mcp_types.JSONRPCMessage(mcp_types.JSONRPCResponse(jsonrpc="2.0", id=req_id, result=result))
                    await s2c_send.send(SessionMessage(resp))

        server_task = asyncio.create_task(server_loop())
        try:
            yield s2c_recv, c2s_send
        finally:
            await c2s_send.aclose()
            await s2c_recv.aclose()
            server_task.cancel()
            try:
                await server_task
            except asyncio.CancelledError:
                pass

    return factory, stats


def test_persistent_mcp_client_reuses_session_and_reconnects_on_drop() -> None:
    factory, stats = _fake_mcp_transport_factory(drop_on_call_number=3)

    async def run() -> None:
        client = mcp_client.PersistentMcpClient(factory, timeout_s=2.0, label="fake")
        try:
            tools = await client.list_tools()
            assert tools == ["t3_thread_list"]
            r1 = await client.call_tool("t3_thread_list", {"projectId": "p1"})
            r2 = await client.call_tool("t3_thread_list", {"projectId": "p2"})
            assert r1["args"]["projectId"] == "p1"
            assert r2["args"]["projectId"] == "p2"
            # One single connection handled list_tools + 2 tool calls.
            assert stats["opens"] == 1

            # Call #3 drops the transport; PersistentMcpClient transparently reconnects and succeeds.
            r3 = await client.call_tool("t3_thread_list", {"projectId": "p3"})
            assert r3["args"]["projectId"] == "p3"
            assert stats["opens"] == 2

            # Tool-level isError raises RuntimeError without killing the healthy session.
            with pytest.raises(RuntimeError, match="bad args"):
                await client.call_tool("fail_tool")
            assert stats["opens"] == 2
        finally:
            await client.close()

    asyncio.run(run())


def test_t3_local_http_mcp_routing_and_write_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("T3CODE_HOME", str(tmp_path / "t3"))

    runtime = tmp_path / "t3" / "userdata" / "server-runtime.json"
    runtime.parent.mkdir(parents=True)
    runtime.write_text(json.dumps({"host": "0.0.0.0", "port": 4123, "serverVersion": "1.0"}))
    assert t3.local_mcp_url() == "http://127.0.0.1:4123/mcp"

    # Populate OAuth token file.
    storage = mcp_client.FileTokenStorage(t3.oauth_token_path())
    asyncio.run(storage.set_tokens(OAuthToken(access_token="live-token", token_type="Bearer")))

    client = t3.T3Code()
    client.binary = "/bin/false"
    assert client.has_http_mcp
    assert client.transport_name == "mcp-http"

    fake_http = AsyncMock()
    fake_http.call_tool.side_effect = [
        {"thread": {"threadId": "t1", "title": "Demo", "status": "idle", "model": "neon"}, "items": [{"text": "hi"}]},
        RuntimeError("connection lost"),
        RuntimeError("connection lost"),
    ]
    client._http_client = fake_http

    async def run() -> None:
        # 1. Successful HTTP MCP read unwraps nested thread payload.
        res = await client.call("t3_thread_read", threadId="t1")
        assert res["title"] == "Demo" and res["items"] == [{"text": "hi"}]

        # 2. Failed read-only HTTP MCP call falls back cleanly to CLI host_tool.
        with patch.object(t3, "host_tool", AsyncMock(return_value={"threads": []})) as cli_fallback:
            res2 = await client.call("t3_thread_list", projectId="p1")
            assert res2 == {"threads": []}
            cli_fallback.assert_awaited_once()

        # 3. Failed mutating write MUST NOT silently retry through CLI host_tool.
        with (
            patch.object(t3, "host_tool", AsyncMock(return_value={"threadId": "t1"})) as cli_write,
            pytest.raises(RuntimeError, match="connection lost"),
        ):
            await client.call("t3_thread_send", threadId="t1", message="hello")
        cli_write.assert_not_awaited()

    asyncio.run(run())
