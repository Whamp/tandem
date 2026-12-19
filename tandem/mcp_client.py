"""Reusable persistent MCP client (Streamable HTTP + stdio) with OAuth token storage.

Keeps one live `mcp.ClientSession` inside a dedicated lifecycle task so `anyio`
cancel scopes always open and close in the same task, avoiding per-call process
startup or handshake overhead across T3 Code and future desktop MCP servers.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import urllib.parse
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from pydantic import AnyUrl

DEFAULT_TIMEOUT_S = 20.0


class FileTokenStorage(TokenStorage):
    """Persists MCP OAuth client registration and tokens in a 0600 JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read_doc(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_doc(self, doc: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".mcp-oauth-", suffix=".tmp", dir=str(self.path.parent))
        try:
            os.chmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, indent=2)
                handle.write("\n")
            os.replace(tmp_name, self.path)
            os.chmod(self.path, 0o600)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp_name)
            raise

    def has_tokens(self) -> bool:
        """Return True if an access token is currently stored on disk."""
        doc = self._read_doc()
        tokens = doc.get("tokens")
        return isinstance(tokens, dict) and bool(tokens.get("access_token"))

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read_doc().get("tokens")
        if not isinstance(raw, dict):
            return None
        try:
            return OAuthToken.model_validate(raw)
        except ValueError:
            return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        doc = self._read_doc()
        raw_previous = doc.get("tokens")
        dumped = tokens.model_dump(mode="json", exclude_none=True)
        if isinstance(raw_previous, dict) and not dumped.get("refresh_token") and raw_previous.get("refresh_token"):
            dumped["refresh_token"] = raw_previous["refresh_token"]
        doc["tokens"] = dumped
        self._write_doc(doc)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read_doc().get("client_info")
        if not isinstance(raw, dict):
            return None
        try:
            return OAuthClientInformationFull.model_validate(raw)
        except ValueError:
            return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        doc = self._read_doc()
        doc["client_info"] = client_info.model_dump(mode="json", exclude_none=True)
        self._write_doc(doc)


def _extract_tool_result(name: str, response: Any) -> dict[str, Any]:
    if getattr(response, "isError", False):
        detail = ""
        for part in getattr(response, "content", None) or []:
            if getattr(part, "type", None) == "text" and getattr(part, "text", None):
                detail = str(part.text).strip()
                break
        raise RuntimeError(f"{name} failed: {detail}" if detail else f"{name} failed")
    structured = getattr(response, "structuredContent", None)
    if structured is not None:
        return structured
    for part in getattr(response, "content", None) or []:
        if getattr(part, "type", None) == "text" and getattr(part, "text", None):
            text = str(part.text)
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
            if isinstance(parsed, dict):
                return parsed
            return {"result": parsed}
    raise RuntimeError(f"{name} returned empty content")


class _RefreshingOAuthClientProvider(OAuthClientProvider):
    """Try `refresh_token` after 401 metadata discovery before falling back to browser login.

    The MCP SDK's default `OAuthClientProvider._initialize()` loads stored tokens without an
    expiry timestamp or discovered `token_endpoint`, so a new process sends an expired access
    token, receives HTTP 401, discovers metadata, and jumps straight to interactive login without
    ever attempting a refresh.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._attempted_refresh_token: str | None = None

    async def _perform_authorization(self) -> httpx.Request:
        if self.context.can_refresh_token():
            assert self.context.current_tokens is not None
            refresh_tok = self.context.current_tokens.refresh_token
            if refresh_tok and refresh_tok != self._attempted_refresh_token:
                self._attempted_refresh_token = refresh_tok
                return await self._refresh_token()
        return await super()._perform_authorization()


class PersistentMcpClient:
    """Maintains one persistent MCP session over Streamable HTTP or stdio."""

    def __init__(
        self,
        factory: Callable[[], AbstractAsyncContextManager[tuple[Any, Any]]],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        label: str = "mcp",
    ) -> None:
        self._factory = factory
        self.timeout_s = timeout_s
        self.label = label
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._session: ClientSession | None = None
        self._ready: asyncio.Event | None = None
        self._stop: asyncio.Event | None = None
        self._startup_error: BaseException | None = None

    @classmethod
    def from_stdio(
        cls,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        label: str = "mcp-stdio",
    ) -> PersistentMcpClient:
        if not argv:
            raise ValueError("MCP stdio argv must not be empty")
        params = StdioServerParameters(command=argv[0], args=argv[1:], env=env)

        def make_cm() -> AbstractAsyncContextManager[tuple[Any, Any]]:
            return stdio_client(params)

        return cls(make_cm, timeout_s=timeout_s, label=label)

    @classmethod
    def from_http(
        cls,
        url: str,
        *,
        auth: httpx.Auth | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        label: str = "mcp-http",
    ) -> PersistentMcpClient:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def make_cm():
            http_timeout = httpx.Timeout(timeout_s, read=max(timeout_s, 60.0))
            async with create_mcp_http_client(headers=headers, timeout=http_timeout, auth=auth) as http_client:
                async with streamable_http_client(url, http_client=http_client) as (read_stream, write_stream, _):
                    yield read_stream, write_stream

        return cls(make_cm, timeout_s=timeout_s, label=label)

    @classmethod
    def from_http_oauth(
        cls,
        url: str,
        token_path: Path,
        *,
        client_name: str = "Tandem",
        scopes: str = "orchestration:read orchestration:operate",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        label: str = "mcp-http-oauth",
    ) -> PersistentMcpClient:
        storage = FileTokenStorage(token_path)

        async def _no_interactive_redirect(_auth_url: str) -> None:
            raise RuntimeError(f"{label} OAuth authorization required (tokens missing or expired)")

        async def _no_interactive_callback() -> tuple[str, str | None]:
            raise RuntimeError(f"{label} OAuth callback unavailable in non-interactive mode")

        metadata = OAuthClientMetadata(
            client_name=client_name,
            redirect_uris=[AnyUrl("http://127.0.0.1/callback")],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
            scope=scopes,
        )
        auth = _RefreshingOAuthClientProvider(
            server_url=url,
            client_metadata=metadata,
            storage=storage,
            redirect_handler=_no_interactive_redirect,
            callback_handler=_no_interactive_callback,
            timeout=timeout_s,
        )
        return cls.from_http(url, auth=auth, timeout_s=timeout_s, label=label)

    @property
    def connected(self) -> bool:
        return self._session is not None and self._task is not None and not self._task.done()

    async def _run_session(self, ready: asyncio.Event, stop: asyncio.Event) -> None:
        try:
            async with self._factory() as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    self._session = session
                    ready.set()
                    await stop.wait()
        except BaseException as exc:
            self._startup_error = exc
            ready.set()
            if not isinstance(exc, asyncio.CancelledError):
                return
            raise
        finally:
            self._session = None

    async def _ensure_connected_locked(self) -> ClientSession:
        if self.connected:
            assert self._session is not None
            return self._session
        await self._close_locked()
        ready = asyncio.Event()
        stop = asyncio.Event()
        self._ready = ready
        self._stop = stop
        self._startup_error = None
        self._task = asyncio.create_task(self._run_session(ready, stop), name=f"tandem-{self.label}")
        try:
            await asyncio.wait_for(ready.wait(), timeout=self.timeout_s)
        except BaseException:
            await self._close_locked()
            raise
        if self._startup_error is not None:
            err = self._startup_error
            await self._close_locked()
            raise RuntimeError(f"{self.label} connection failed: {err}") from err
        if self._session is None:
            await self._close_locked()
            raise RuntimeError(f"{self.label} closed before initialization")
        return self._session

    async def _close_locked(self) -> None:
        task = self._task
        stop = self._stop
        self._task = None
        self._stop = None
        self._ready = None
        self._session = None
        if stop is not None:
            stop.set()
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (TimeoutError, BaseException):
                task.cancel()
                with suppress(BaseException):
                    await task

    async def connect(self) -> None:
        """Eagerly open and initialize the persistent MCP session."""
        async with self._lock:
            await self._ensure_connected_locked()

    async def list_tools(self) -> list[str]:
        """Return tool names advertised by the connected MCP server."""
        async with self._lock:
            session = await self._ensure_connected_locked()
            result = await asyncio.wait_for(session.list_tools(), timeout=self.timeout_s)
            return [t.name for t in result.tools]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call an MCP tool over the persistent session, reconnecting once if dropped."""
        args = arguments or {}
        async with self._lock:
            last_error: Exception | None = None
            for attempt in range(2):
                session = await self._ensure_connected_locked()
                try:
                    response = await asyncio.wait_for(session.call_tool(name, args), timeout=self.timeout_s)
                    return _extract_tool_result(name, response)
                except RuntimeError:
                    raise
                except Exception as exc:
                    last_error = exc
                    await self._close_locked()
                    if attempt == 1:
                        break
            raise RuntimeError(f"{self.label} tool {name} failed: {last_error}") from last_error

    async def close(self) -> None:
        """Cleanly shut down the persistent MCP session."""
        async with self._lock:
            await self._close_locked()


async def authorize_http_mcp(
    url: str,
    token_path: Path,
    *,
    client_name: str = "Tandem Voice",
    scopes: str = "orchestration:read orchestration:operate",
    open_url: Callable[[str], Awaitable[None]] | None = None,
    timeout_s: float = 180.0,
) -> list[str]:
    """Run the standard MCP OAuth 2.1 PKCE browser flow and store tokens in `token_path`.

    Returns the list of tool names reported by the server after initialization.
    """
    result_future: asyncio.Future[tuple[str, str | None]] = asyncio.get_running_loop().create_future()

    async def handle_callback(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.read(8192), timeout=5.0)
            first_line = raw.decode("utf-8", "replace").splitlines()[0] if raw else ""
            parts = first_line.split()
            target = parts[1] if len(parts) >= 2 else "/"
            parsed = urllib.parse.urlparse(target)
            query = urllib.parse.parse_qs(parsed.query)
            if "error" in query:
                err = query["error"][0]
                desc = query.get("error_description", [""])[0]
                body = f"<html><body><h2>Authorization denied</h2><p>{err}: {desc}</p></body></html>"
                if not result_future.done():
                    result_future.set_exception(RuntimeError(f"OAuth denied: {err} {desc}".strip()))
            elif "code" in query:
                code = query["code"][0]
                state = query.get("state", [None])[0]
                body = "<html><body><h2>Tandem connected</h2><p>You can close this tab.</p></body></html>"
                if not result_future.done():
                    result_future.set_result((code, state))
            else:
                body = "<html><body><p>Waiting for OAuth callback.</p></body></html>"
            resp = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(body.encode('utf-8'))}\r\n"
                "Connection: close\r\n\r\n"
                f"{body}"
            )
            writer.write(resp.encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle_callback, host="127.0.0.1", port=0)
    sockets = server.sockets
    assert sockets
    port = sockets[0].getsockname()[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    storage = FileTokenStorage(token_path)

    async def on_redirect(auth_url: str) -> None:
        if open_url is not None:
            await open_url(auth_url)
        else:
            import webbrowser

            webbrowser.open(auth_url)

    async def on_callback() -> tuple[str, str | None]:
        return await asyncio.wait_for(result_future, timeout=timeout_s)

    metadata = OAuthClientMetadata(
        client_name=client_name,
        redirect_uris=[AnyUrl(redirect_uri)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
        scope=scopes,
    )
    auth = OAuthClientProvider(
        server_url=url,
        client_metadata=metadata,
        storage=storage,
        redirect_handler=on_redirect,
        callback_handler=on_callback,
        timeout=timeout_s,
    )

    async with server:
        client = PersistentMcpClient.from_http(url, auth=auth, timeout_s=timeout_s, label="t3-oauth")
        try:
            await client.connect()
            return await client.list_tools()
        finally:
            await client.close()
