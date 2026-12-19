"""Native browser and Google Messages providers backed by persistent `browse mcp`.

Both providers share one persistent `browse mcp` stdio session (zero per-call CLI
startup), isolate Tandem's tabs inside `group="tandem"` so the user's own browser tabs
are never touched, and keep raw MCP tool schemas out of the planner prompt.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

from tandem.mcp_client import PersistentMcpClient
from tandem.native_apps import _expand_path, load_provider_config

TANDEM_TAB_GROUP = "tandem"
_FLOW_BEGIN = "<<<tandem-web-result>>>"
_FLOW_END = "<<<end>>>"
_REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SIGN_IN_RE = re.compile(
    r"accounts\.google\.com|/ap/(signin|cvf)|signin|sign-in|/login|logon|/web/authentication",
    re.IGNORECASE,
)


def _find_browse_bin(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    found = shutil.which("browse")
    if found:
        return found
    candidate = Path.home() / ".local/bin/browse"
    return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None


def _validate_http_url(raw: str) -> str:
    url = raw.strip()
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must start with http:// or https:// and include a host")
    return url


def _extract_execute_envelope(raw_result: dict[str, Any]) -> Any:
    """Unwrap either a JSON result or a delimited flow envelope from `browse execute`."""
    text = raw_result.get("text")
    if isinstance(text, str) and _FLOW_BEGIN in text and _FLOW_END in text:
        body = text.split(_FLOW_BEGIN, 1)[1].split(_FLOW_END, 1)[0]
        return json.loads(body)
    if "result" in raw_result and isinstance(raw_result["result"], str):
        val = raw_result["result"]
        if _FLOW_BEGIN in val and _FLOW_END in val:
            body = val.split(_FLOW_BEGIN, 1)[1].split(_FLOW_END, 1)[0]
            return json.loads(body)
    return raw_result


class BrowseBridge:
    """Shared persistent `browse mcp` stdio session for browser and webapp providers."""

    def __init__(self, *, binary: str | None = None, timeout_s: float = 45.0) -> None:
        self.binary = _find_browse_bin(binary)
        self.timeout_s = timeout_s
        self._mcp: PersistentMcpClient | None = None

    def available(self) -> bool:
        return bool(self.binary)

    def _client(self) -> PersistentMcpClient:
        if self._mcp is None:
            if not self.binary:
                raise RuntimeError("browse binary not found")
            self._mcp = PersistentMcpClient.from_stdio(
                [self.binary, "mcp"],
                timeout_s=self.timeout_s,
                label="browse-mcp",
            )
        return self._mcp

    async def status(self) -> dict[str, Any]:
        return await self._client().call_tool("status", {})

    async def tabs(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return await self._client().call_tool("tabs", arguments)

    async def execute(
        self,
        code: str,
        *,
        tab: int | str | None = None,
        timeout_ms: int = 30_000,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"code": code, "timeoutMs": timeout_ms}
        if tab is not None:
            args["tab"] = tab
        return await self._client().call_tool("execute", args)

    async def close(self) -> None:
        client = self._mcp
        self._mcp = None
        if client is not None:
            await client.close()


# ---------------------------------------------------------------------------
# Browser (Chromium via persistent browse MCP, isolated to group="tandem")
# ---------------------------------------------------------------------------

BROWSER_HELP = """Chromium browser via persistent browse MCP (background tabs only; never touches user tabs). Write ONE command:
native "browser status"               (check Chromium connection)
native "browser tabs"                 (list Tandem's open tabs, assigns handles B1, B2...)
native "browser open https://..."     (open URL in a background tab, returns handle B1)
native "browser read B1"              (read title, URL, and visible page text from B1 or an https:// URL)
native "browser snapshot B1"          (interactive element refs like e12; optional filter words after B1)
native "browser close B1"             (close one Tandem tab, or "browser close all")
native "browser click B1 e12"         (click snapshot ref in tab B1; requires confirmation)
native "browser fill B1 e12 text"     (fill snapshot ref in tab B1; requires confirmation)"""


class BrowserProvider:
    """Background-tab Chromium controller over persistent `browse mcp`."""

    name = "browser"
    aliases: tuple[str, ...] = ("web",)
    summary = "Chromium background tabs, reading, and interaction (browse MCP)"
    help_text = BROWSER_HELP

    def __init__(self, *, bridge: BrowseBridge | None = None) -> None:
        self.bridge = bridge or BrowseBridge()
        self._owns_bridge = bridge is None
        self.tabs_map: dict[str, dict[str, Any]] = {}
        self.writes: set[tuple[str, ...]] = set()

    def available(self) -> bool:
        return self.bridge.available()

    def begin_request(self) -> None:
        self.writes.clear()

    def _resolve_tab(self, handle: str) -> dict[str, Any]:
        entry = self.tabs_map.get(handle)
        if entry is None:
            raise ValueError("List or open a browser tab first (browser tabs / browser open) and use a handle like B1")
        return entry

    def _index_tabs(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self.tabs_map.clear()
        compact: list[dict[str, Any]] = []
        for row in rows[:20]:
            tab_id = row.get("tab") if "tab" in row else row.get("id")
            if tab_id is None:
                continue
            handle = f"B{len(self.tabs_map) + 1}"
            entry = {
                "tab": tab_id,
                "url": str(row.get("url") or ""),
                "title": str(row.get("title") or ""),
            }
            self.tabs_map[handle] = entry
            compact.append({"handle": handle, **entry})
        return compact

    def _register_tab(self, tab_id: int | str, url: str, title: str) -> str:
        for handle, entry in self.tabs_map.items():
            if entry["tab"] == tab_id:
                entry["url"] = url
                entry["title"] = title
                return handle
        handle = f"B{len(self.tabs_map) + 1}"
        self.tabs_map[handle] = {"tab": tab_id, "url": url, "title": title}
        return handle

    def confirmation(self, text: str) -> str | None:
        rest = text.removeprefix("browser ").removeprefix("web ").strip()
        if rest.startswith("click "):
            parts = rest[6:].strip().split()
            if len(parts) != 2:
                return "Click browser element?"
            tab = self._resolve_tab(parts[0])
            where = tab["title"] or tab["url"] or parts[0]
            return f"Click element {parts[1]} in browser tab?\n\nTab: {where} ({parts[0]})"
        if rest.startswith("fill "):
            parts = rest[5:].strip().split(" ", 2)
            if len(parts) < 3:
                return "Fill browser input?"
            tab = self._resolve_tab(parts[0])
            where = tab["title"] or tab["url"] or parts[0]
            return f"Fill element {parts[1]} in browser tab?\n\nTab: {where} ({parts[0]})\nText: {parts[2][:200]}"
        return None

    async def _read_tab(self, tab_id: int | str) -> dict[str, Any]:
        code = (
            "const url = page.url();\n"
            "const title = await page.title();\n"
            "const text = await page.evaluate(() => (document.body?.innerText || '').replace(/\\s+/g, ' ').trim());\n"
            f"return {json.dumps(_FLOW_BEGIN)} + JSON.stringify({{url, title, text: text.slice(0, 2500)}}) + {json.dumps(_FLOW_END)};\n"
        )
        raw = await self.bridge.execute(code, tab=tab_id, timeout_ms=20_000)
        return _extract_execute_envelope(raw)

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        stripped = text.removeprefix("browser ").removeprefix("web ").strip()
        op, _, arg = stripped.partition(" ")
        arg = arg.strip()

        if op == "status":
            st = await self.bridge.status()
            browsers = (st.get("extension") or {}).get("browsers") or []
            return {
                "connected": bool(st.get("connected")),
                "pairing": st.get("pairingState"),
                "browsers": [
                    {"id": b.get("id"), "name": b.get("name"), "connected": b.get("connected")} for b in browsers
                ],
                "next_step": st.get("nextStep"),
            }

        if op == "tabs":
            res = await self.bridge.tabs({"action": "list", "group": TANDEM_TAB_GROUP})
            raw_tabs = res.get("tabs")
            rows: list[dict[str, Any]] = raw_tabs if isinstance(raw_tabs, list) else []
            return {"count": len(rows), "tabs": self._index_tabs(rows)}

        if op == "open":
            url = _validate_http_url(arg)
            res = await self.bridge.tabs({"action": "new", "url": url, "group": TANDEM_TAB_GROUP})
            tab_id = res.get("tab")
            if tab_id is None:
                raise RuntimeError(f"browse tabs new returned no tab id: {res}")
            final_url = str(res.get("url") or url)
            title = str(res.get("title") or "")
            handle = self._register_tab(tab_id, final_url, title)
            return {"handle": handle, "tab": tab_id, "url": final_url, "title": title}

        if op == "read":
            if not arg:
                raise ValueError("browser read requires a tab handle like B1 or an https:// URL")
            if arg.startswith(("http://", "https://")):
                url = _validate_http_url(arg)
                opened = await self.bridge.tabs({"action": "new", "url": url, "group": TANDEM_TAB_GROUP})
                tab_id = opened.get("tab")
                if tab_id is None:
                    raise RuntimeError(f"browse tabs new returned no tab id: {opened}")
                try:
                    data = await self._read_tab(tab_id)
                finally:
                    try:
                        await self.bridge.tabs({"action": "close", "tab": tab_id})
                    except Exception:
                        pass
                return {
                    "url": data.get("url") or url,
                    "title": data.get("title") or "",
                    "text": data.get("text") or "",
                    "ephemeral": True,
                }
            entry = self._resolve_tab(arg)
            data = await self._read_tab(entry["tab"])
            entry["url"] = str(data.get("url") or entry["url"])
            entry["title"] = str(data.get("title") or entry["title"])
            return {
                "handle": arg,
                "url": entry["url"],
                "title": entry["title"],
                "text": data.get("text") or "",
            }

        if op == "snapshot":
            handle, _, find = arg.partition(" ")
            entry = self._resolve_tab(handle.strip())
            opts: dict[str, Any] = {"interactive": True}
            if find.strip():
                opts["find"] = find.strip()
            code = (
                f"const snap = await snapshot({json.dumps(opts)});\n"
                "const url = page.url();\n"
                "const title = await page.title();\n"
                "const text = typeof snap === 'string' ? snap : JSON.stringify(snap);\n"
                f"return {json.dumps(_FLOW_BEGIN)} + JSON.stringify({{url, title, snapshot: text.slice(0, 2500)}}) + {json.dumps(_FLOW_END)};\n"
            )
            raw = await self.bridge.execute(code, tab=entry["tab"], timeout_ms=20_000)
            data = _extract_execute_envelope(raw)
            entry["url"] = str(data.get("url") or entry["url"])
            entry["title"] = str(data.get("title") or entry["title"])
            return {
                "handle": handle.strip(),
                "url": entry["url"],
                "title": entry["title"],
                "snapshot": data.get("snapshot") or "",
            }

        if op == "close":
            if arg == "all":
                await self.bridge.tabs({"action": "close", "group": TANDEM_TAB_GROUP})
                self.tabs_map.clear()
                return {"closed": "all"}
            entry = self._resolve_tab(arg)
            await self.bridge.tabs({"action": "close", "tab": entry["tab"]})
            self.tabs_map.pop(arg, None)
            return {"closed": arg, "title": entry["title"]}

        if op == "click":
            parts = arg.split()
            if len(parts) != 2:
                raise ValueError("browser click requires: B1 e12")
            handle, ref_id = parts
            if not _REF_RE.fullmatch(ref_id):
                raise ValueError(f"Invalid snapshot ref: {ref_id!r}")
            entry = self._resolve_tab(handle)
            key = ("click", str(entry["tab"]), ref_id)
            if key in self.writes:
                raise ValueError("Repeated browser click")
            self.writes.add(key)
            code = (
                f"await ref({json.dumps(ref_id)}).click();\n"
                "await page.waitForTimeout(300);\n"
                f"return {json.dumps(_FLOW_BEGIN)} + JSON.stringify({{url: page.url(), title: await page.title()}}) + {json.dumps(_FLOW_END)};\n"
            )
            raw = await self.bridge.execute(code, tab=entry["tab"], timeout_ms=20_000)
            data = _extract_execute_envelope(raw)
            entry["url"] = str(data.get("url") or entry["url"])
            entry["title"] = str(data.get("title") or entry["title"])
            return {"clicked": ref_id, "handle": handle, "url": entry["url"], "title": entry["title"]}

        if op == "fill":
            parts = arg.split(" ", 2)
            if len(parts) < 3 or not parts[2].strip():
                raise ValueError("browser fill requires: B1 e12 text")
            handle, ref_id, value = parts[0], parts[1], parts[2]
            if not _REF_RE.fullmatch(ref_id):
                raise ValueError(f"Invalid snapshot ref: {ref_id!r}")
            entry = self._resolve_tab(handle)
            key = ("fill", str(entry["tab"]), ref_id, value)
            if key in self.writes:
                raise ValueError("Repeated browser fill")
            self.writes.add(key)
            code = (
                f"await ref({json.dumps(ref_id)}).fill({json.dumps(value)});\n"
                f"return {json.dumps(_FLOW_BEGIN)} + JSON.stringify({{url: page.url(), title: await page.title()}}) + {json.dumps(_FLOW_END)};\n"
            )
            raw = await self.bridge.execute(code, tab=entry["tab"], timeout_ms=20_000)
            data = _extract_execute_envelope(raw)
            return {"filled": ref_id, "handle": handle, "url": data.get("url") or entry["url"]}

        raise ValueError("Unsupported browser operation")

    async def close(self) -> None:
        if self._owns_bridge:
            await self.bridge.close()


# ---------------------------------------------------------------------------
# Google Messages (reuses ~/.config/tandem/web-flows/messages over persistent browse MCP)
# ---------------------------------------------------------------------------

MESSAGES_HELP = """Google Messages (SMS and RCS via persistent browse MCP; respects single-window lock). Write ONE command:
native "messages recent"              (newest 15 conversations without marking read; assigns M1, M2...)
native "messages unread"              (unread conversations only)
native "messages search Alex"          (filter recent conversations by sender or latest text)
native "messages read M1"             (read recent messages in conversation M1, preserving unread state)
native "messages code"                (newest 2FA/verification code from texts; optional sender match after code)
native "messages archive M1"          (archive conversation M1; requires confirmation)
native "messages mark-unread M1"      (mark conversation M1 unread; requires confirmation)
native "messages mark-read M1"        (mark conversation M1 read; requires confirmation)
native "messages mute M1"             (mute conversation M1; requires confirmation)
native "messages unmute M1"           (unmute conversation M1; requires confirmation)"""


class MessagesProvider:
    """Google Messages provider running saved flows over persistent `browse mcp`."""

    name = "messages"
    aliases: tuple[str, ...] = ("sms",)
    summary = "Google Messages SMS/RCS reading, 2FA codes, and thread triage"
    help_text = MESSAGES_HELP

    def __init__(
        self,
        *,
        bridge: BrowseBridge | None = None,
        flows_dir: Path | None = None,
        state_dir: Path | None = None,
        web_script: Path | None = None,
        home: Path | None = None,
    ) -> None:
        self.bridge = bridge or BrowseBridge()
        self._owns_bridge = bridge is None
        cfg = load_provider_config(home=home).get("messages")
        msg_cfg = cfg if isinstance(cfg, dict) else {}
        root = home or Path.home()
        if flows_dir is not None:
            self.flows_dir = flows_dir
        elif os.environ.get("TANDEM_WEB_FLOWS_DIR"):
            self.flows_dir = _expand_path(os.environ["TANDEM_WEB_FLOWS_DIR"], home=home)
        elif msg_cfg.get("flows_dir"):
            self.flows_dir = _expand_path(msg_cfg["flows_dir"], home=home)
        else:
            self.flows_dir = root / ".config/tandem/web-flows"

        if state_dir is not None:
            self.state_dir = state_dir
        elif os.environ.get("TANDEM_WEB_STATE_DIR"):
            self.state_dir = _expand_path(os.environ["TANDEM_WEB_STATE_DIR"], home=home)
        elif msg_cfg.get("state_dir"):
            self.state_dir = _expand_path(msg_cfg["state_dir"], home=home)
        else:
            self.state_dir = root / ".local/state/tandem"

        if web_script is not None:
            self.web_script = web_script
        elif os.environ.get("TANDEM_WEB_SCRIPT"):
            self.web_script = _expand_path(os.environ["TANDEM_WEB_SCRIPT"], home=home)
        elif msg_cfg.get("web_script"):
            self.web_script = _expand_path(msg_cfg["web_script"], home=home)
        else:
            self.web_script = root / ".config/tandem/web"
        self.conversations: dict[str, dict[str, Any]] = {}
        self.writes: set[tuple[str, str]] = set()
        self._flow_lock = asyncio.Lock()

    def available(self) -> bool:
        return self.bridge.available() and (self.flows_dir / "messages" / "conversations.js").is_file()

    def begin_request(self) -> None:
        self.writes.clear()

    def _resolve_conversation(self, handle: str) -> dict[str, Any]:
        entry = self.conversations.get(handle)
        if entry is None:
            raise ValueError("List Google Messages first (messages recent / search) and use a handle like M1")
        return entry

    def _index_conversations(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self.conversations.clear()
        compact: list[dict[str, Any]] = []
        for row in rows[:20]:
            cid = str(row.get("id") or "")
            if not cid:
                continue
            handle = f"M{len(self.conversations) + 1}"
            self.conversations[handle] = {"id": cid, "name": str(row.get("name") or "")}
            compact.append(
                {
                    "handle": handle,
                    "name": row.get("name") or "",
                    "unread": bool(row.get("unread")),
                    "when": row.get("when") or "",
                    "day": row.get("day"),
                    "text": str(row.get("text") or "")[:180],
                }
            )
        return compact

    def _flow_source(self, flow: str) -> str:
        flow_path = self.flows_dir / "messages" / f"{flow}.js"
        if not flow_path.is_file():
            raise RuntimeError(f"Missing Google Messages flow: {flow_path}")
        parts: list[str] = []
        for shared in (self.flows_dir / "_shared.js", self.flows_dir / "messages" / "_shared.js"):
            if shared.is_file():
                parts.append(shared.read_text(encoding="utf-8"))
        parts.append(flow_path.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def _wrap_flow(self, body: str, args: dict[str, str]) -> str:
        return (
            f"const args = {json.dumps(args)};\n"
            "let out;\n"
            "try {\n"
            f"  out = {{ result: await (async () => {{\n{body}\n  }})() }};\n"
            "} catch (e) {\n"
            '  let url = "", title = "";\n'
            "  try { url = page.url(); title = await page.title(); } catch (_) {}\n"
            "  out = { failure: { error: String((e && e.message) || e), url, title } };\n"
            "} finally {\n"
            "  for (const p of context.pages()) { try { await p.close(); } catch (e) {} }\n"
            "}\n"
            f"return {json.dumps(_FLOW_BEGIN)} + JSON.stringify(out) + {json.dumps(_FLOW_END)};\n"
        )

    def _spawn_return_app(self) -> None:
        if not self.web_script.is_file():
            return
        try:
            subprocess.Popen(
                [sys.executable, str(self.web_script), "--return-app", "messages"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass

    async def _run_flow(self, flow: str, args: dict[str, str]) -> dict[str, Any]:
        """Run a saved Messages flow under the shared single-window lock."""
        code = self._wrap_flow(self._flow_source(flow), args)
        async with self._flow_lock:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            lock_path = self.state_dir / "web-messages.lock"
            lock_fh = await asyncio.to_thread(open, lock_path, "w", encoding="utf-8")
            try:
                if fcntl is not None:
                    await asyncio.to_thread(fcntl.flock, lock_fh.fileno(), fcntl.LOCK_EX)
                raw = await self.bridge.execute(code, timeout_ms=45_000)
            finally:
                try:
                    if fcntl is not None:
                        await asyncio.to_thread(fcntl.flock, lock_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_fh.close()
        self._spawn_return_app()

        envelope = _extract_execute_envelope(raw)
        if not isinstance(envelope, dict):
            raise RuntimeError(f"Messages flow {flow} returned unexpected payload")
        if "failure" in envelope:
            failure = envelope["failure"] or {}
            where = urllib.parse.urlsplit(str(failure.get("url") or ""))
            loc = f"{where.netloc}{where.path}" or "no page"
            err = str(failure.get("error") or "flow failed")
            if _SIGN_IN_RE.search(loc) or err.startswith("not signed in"):
                raise RuntimeError(f"Google Messages requires sign-in (tab ended at {loc})")
            raise RuntimeError(f"Google Messages {flow} failed: {err} ({loc})")
        result = envelope.get("result")
        return result if isinstance(result, dict) else {"result": result}

    def confirmation(self, text: str) -> str | None:
        stripped = text.removeprefix("messages ").removeprefix("sms ").strip()
        op, _, arg = stripped.partition(" ")
        action_labels = {
            "archive": "Archive",
            "mark-unread": "Mark unread",
            "mark-read": "Mark read",
            "mute": "Mute",
            "unmute": "Unmute",
        }
        label = action_labels.get(op)
        if not label:
            return None
        conv = self._resolve_conversation(arg.strip())
        return f"{label} Google Messages thread with {conv['name']} ({arg.strip()})?"

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        stripped = text.removeprefix("messages ").removeprefix("sms ").strip()
        op, _, arg = stripped.partition(" ")
        arg = arg.strip()

        if op in {"recent", "list"}:
            limit = int(arg) if arg.isdigit() else 15
            limit = max(1, min(limit, 30))
            res = await self._run_flow("conversations", {"limit": str(limit)})
            rows = res.get("conversations") or []
            return {
                "unread_count": int(res.get("unread") or 0),
                "count": len(rows),
                "conversations": self._index_conversations(rows),
            }

        if op == "unread":
            res = await self._run_flow("conversations", {"limit": "30", "unread": "yes"})
            rows = res.get("conversations") or []
            return {
                "unread_count": int(res.get("unread") or len(rows)),
                "count": len(rows),
                "conversations": self._index_conversations(rows),
            }

        if op == "search":
            if not arg:
                raise ValueError("messages search requires search words")
            res = await self._run_flow("conversations", {"limit": "50", "match": arg})
            rows = res.get("conversations") or []
            return {
                "query": arg,
                "count": len(rows),
                "conversations": self._index_conversations(rows),
            }

        if op == "read":
            parts = arg.split()
            if not parts:
                raise ValueError("messages read requires a handle like M1")
            handle = parts[0]
            last_n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 12
            last_n = max(1, min(last_n, 30))
            conv = self._resolve_conversation(handle)
            res = await self._run_flow(
                "read-thread",
                {"conversation_id": conv["id"], "last": str(last_n), "keep_unread": "yes"},
            )
            msgs = res.get("messages") or []
            return {
                "handle": handle,
                "name": res.get("name") or conv["name"],
                "was_unread": bool(res.get("was_unread")),
                "count": len(msgs),
                "messages": msgs[-last_n:],
            }

        if op == "code":
            flow_args: dict[str, str] = {"minutes": "15", "wait": "0"}
            if arg:
                flow_args["match"] = arg
            return await self._run_flow("code", flow_args)

        manage_map = {
            "archive": "archive",
            "mark-unread": "unread",
            "mark-read": "read",
            "mute": "mute",
            "unmute": "unmute",
        }
        if op in manage_map:
            handle = arg.strip()
            conv = self._resolve_conversation(handle)
            key = (op, conv["id"])
            if key in self.writes:
                raise ValueError(f"Repeated messages {op}")
            self.writes.add(key)
            res = await self._run_flow("manage", {"action": manage_map[op], "conversation_id": conv["id"]})
            return {"action": op, "handle": handle, "name": conv["name"], "result": res}

        raise ValueError("Unsupported Messages operation")

    async def close(self) -> None:
        if self._owns_bridge:
            await self.bridge.close()
