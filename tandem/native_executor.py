"""Native Executor V2 MCP hub provider for Tandem.

Connects to the user's self-hosted Executor MCP endpoint (discovered from
`EXECUTOR_MCP_URL` or local agent MCP configs like `~/.pi/agent/mcp.json`) over
one persistent Streamable HTTP MCP session with OAuth 2.1 PKCE tokens stored at
`~/.config/tandem/executor-oauth.json` (`0600`).

Exposes read-only discovery (`tools`, `search`, `describe`) as `allow` and
code execution (`run ...`) strictly behind Freefall's `confirm` gate.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

from tandem.mcp_client import FileTokenStorage, PersistentMcpClient, authorize_http_mcp

DEFAULT_TOKEN_PATH = Path.home() / ".config/tandem/executor-oauth.json"
DEFAULT_SCOPES = "mcp offline_access"

EXECUTOR_HELP = """Executor MCP hub (connected local and cloud services via one OAuth endpoint). Write ONE command:
native "executor status"                         (verify Executor connection and advertised MCP tools)
native "executor search unraid"                  (search connected apps and tool paths; omit query to list namespaces)
native "executor describe tools.unraid.get_array_status"  (inspect exact schema for a tool path)
native "executor call tools.unraid.get_array_status {}"   (call one tool with JSON input; requires confirmation)
native "executor run return await tools.unraid.get_array_status({});"  (run a multi-step JS snippet; requires confirmation)"""


def _url_from_mcp_entry(entry: Any) -> str | None:
    if not isinstance(entry, dict) or entry.get("enabled", True) is False:
        return None
    url = entry.get("url") or entry.get("serverUrl")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url.rstrip("/")
    args = entry.get("args")
    if isinstance(args, list):
        for idx, item in enumerate(args):
            if item == "--host" and idx + 1 < len(args):
                host = args[idx + 1]
                if isinstance(host, str) and host.startswith(("http://", "https://")):
                    base = host.rstrip("/")
                    return base if base.endswith("/mcp") else f"{base}/mcp"
            elif isinstance(item, str) and item.startswith("--host="):
                host = item.removeprefix("--host=").strip()
                if host.startswith(("http://", "https://")):
                    base = host.rstrip("/")
                    return base if base.endswith("/mcp") else f"{base}/mcp"
    return None


def discover_executor_url(home: Path | None = None) -> str | None:
    """Discover the configured Executor MCP URL from env or local agent MCP configs."""
    env_url = os.environ.get("EXECUTOR_MCP_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")

    root = home or Path.home()
    json_paths = (
        root / ".pi/agent/mcp.json",
        root / ".claude.json",
        root / ".gemini/config/mcp_config.json",
    )
    for path in json_paths:
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        servers = doc.get("mcpServers") or doc.get("servers") or {}
        if not isinstance(servers, dict):
            continue
        found = _url_from_mcp_entry(servers.get("executor"))
        if found:
            return found

    codex_cfg = root / ".codex/config.toml"
    if codex_cfg.is_file():
        try:
            doc = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}
        found = _url_from_mcp_entry((doc.get("mcp_servers") or {}).get("executor"))
        if found:
            return found
    return None


def _trim_payload(value: Any, *, max_chars: int = 2400) -> Any:
    """Bound large Executor JSON/text replies so tool output never floods planner context."""
    encoded = json.dumps(value, ensure_ascii=False)
    if len(encoded) <= max_chars:
        return value
    return {"truncated": True, "preview": encoded[:max_chars]}


class ExecutorProvider:
    """Persistent Streamable HTTP OAuth MCP client for Executor V2."""

    name = "executor"
    aliases: tuple[str, ...] = ("exec",)
    summary = "Executor MCP hub (Unraid, Exa, UniFi, Z.ai, and other connected services)"
    help_text = EXECUTOR_HELP

    def __init__(
        self,
        *,
        url: str | None = None,
        token_path: Path | None = None,
        scopes: str = DEFAULT_SCOPES,
    ) -> None:
        self.url = url.rstrip("/") if url else discover_executor_url()
        self.token_path = token_path or DEFAULT_TOKEN_PATH
        self.scopes = scopes
        self._mcp: PersistentMcpClient | None = None
        self.writes: set[str] = set()

    def available(self) -> bool:
        return bool(self.url) and FileTokenStorage(self.token_path).has_tokens()

    def begin_request(self) -> None:
        self.writes.clear()

    def _client(self) -> PersistentMcpClient:
        if self._mcp is None:
            if not self.url:
                raise RuntimeError("Executor MCP URL not configured")
            self._mcp = PersistentMcpClient.from_http_oauth(
                self.url,
                self.token_path,
                client_name="Tandem Voice",
                scopes=self.scopes,
                timeout_s=30.0,
                label="executor-mcp",
            )
        return self._mcp

    def confirmation(self, text: str) -> str | None:
        rest = text.removeprefix("executor ").removeprefix("exec ").strip()
        if rest.startswith("call "):
            path, _, raw_in = rest[5:].strip().partition(" ")
            return f"Call Executor tool {path.strip()}?\n\nInput: {(raw_in.strip() or '{}')[:240]}"
        if rest.startswith("run "):
            code = rest[4:].strip()
            return f"Run code in Executor MCP?\n\n{code[:300]}"
        return None

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        stripped = text.removeprefix("executor ").removeprefix("exec ").strip()
        op, _, arg = stripped.partition(" ")
        arg = arg.strip()
        client = self._client()

        if op in {"status", "tools"}:
            tools = await client.list_tools()
            return {"url": self.url, "connected": True, "tools": tools}

        if op == "search":
            params: dict[str, Any] = {"limit": 10}
            if arg:
                params["query"] = arg
            res = await client.call_tool("search", params)
            items = [
                {
                    "path": it.get("path"),
                    "description": str(it.get("description") or "")[:140],
                }
                for it in (res.get("items") or [])
                if isinstance(it, dict)
            ]
            namespaces = [ns.get("path") if isinstance(ns, dict) else ns for ns in (res.get("namespaces") or [])[:20]]
            if items or namespaces:
                return {"query": arg, "items": items, "namespaces": namespaces}
            return {"query": arg, "result": _trim_payload(res)}

        if op == "describe":
            paths = [p.strip() for p in arg.replace(",", " ").split() if p.strip()]
            if not paths:
                raise ValueError(
                    "executor describe requires one or more tool paths (e.g. tools.unraid.get_array_status)"
                )
            res = await client.call_tool("describe", {"paths": paths})
            return {"paths": paths, "result": _trim_payload(res)}

        if op == "call":
            path, _, raw_in = arg.partition(" ")
            path = path.strip()
            if not path:
                raise ValueError("executor call requires: tools.<app>.<tool> [json-input]")
            raw_in = raw_in.strip()
            tool_input: Any = json.loads(raw_in) if raw_in else {}
            dedup_key = f"call:{path}:{json.dumps(tool_input, sort_keys=True)}"
            if dedup_key in self.writes:
                raise ValueError("Repeated Executor call")
            self.writes.add(dedup_key)
            res = await client.call_tool("call", {"calls": {"path": path, "input": tool_input}})
            return {"called": path, "result": _trim_payload(res)}

        if op == "run":
            if not arg:
                raise ValueError("executor run requires a JavaScript expression/body")
            dedup_key = f"run:{arg}"
            if dedup_key in self.writes:
                raise ValueError("Repeated Executor run")
            self.writes.add(dedup_key)
            res = await client.call_tool("execute", {"code": arg})
            return {"executed": True, "result": _trim_payload(res)}

        raise ValueError("Unsupported Executor operation")

    async def close(self) -> None:
        client = self._mcp
        self._mcp = None
        if client is not None:
            await client.close()


async def _main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "status"
    prov = ExecutorProvider()
    if action == "status":
        info: dict[str, Any] = {
            "url": prov.url,
            "token_path": str(prov.token_path),
            "has_tokens": FileTokenStorage(prov.token_path).has_tokens(),
            "available": prov.available(),
        }
        if prov.available():
            try:
                info["tools"] = await prov._client().list_tools()
            except Exception as exc:
                info["error"] = str(exc)
            finally:
                await prov.close()
        print(json.dumps(info, indent=2))
        return 0
    if action == "auth":
        if not prov.url:
            print(
                "Executor MCP URL not found (set EXECUTOR_MCP_URL or configure executor in ~/.pi/agent/mcp.json).",
                file=sys.stderr,
            )
            return 1
        print(f"Authorizing Tandem Voice against {prov.url} ...")
        tools = await authorize_http_mcp(
            prov.url,
            prov.token_path,
            client_name="Tandem Voice",
            scopes=prov.scopes,
        )
        print(json.dumps({"authorized": True, "url": prov.url, "tools": tools}, indent=2))
        return 0
    print("Usage: python -m tandem.native_executor [status|auth]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv)))
