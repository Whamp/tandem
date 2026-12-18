"""Native Signal provider backed by persistent `signal-cli` JSON-RPC 2.0.

Static inspection of Signal Desktop (`app.asar` via `rea`) shows it exposes no
local HTTP/WebSocket server or D-Bus messaging API and encrypts its SQLite store
with OS safeStorage. The clean, sanctioned local integration on Linux is a linked
`signal-cli` companion device speaking JSON-RPC 2.0 over a persistent UNIX socket
or warm `signal-cli jsonRpc` stdio process (avoiding per-call JVM startup).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

SIGNAL_HELP = """Signal messenger via persistent signal-cli JSON-RPC (linked companion device). Write ONE command:
native "signal status"           (check signal-cli connection and linked account)
native "signal contacts"         (list contacts, optional filter words; assigns handles S1, S2...)
native "signal groups"           (list groups, optional filter words; assigns handles G1, G2...)
native "signal recent"           (fetch newest incoming messages; assigns sender handles S1, S2...)
native "signal send S1 Hello"    (send a Signal message to contact S1 or group G1; requires confirmation)"""


def discover_signal_accounts(data_dir: Path | None = None) -> list[str]:
    """Return linked/registered Signal account numbers from signal-cli's data folder."""
    base = data_dir or Path(os.environ.get("SIGNAL_CLI_DATA_DIR") or (Path.home() / ".local/share/signal-cli"))
    accounts_file = base / "data" / "accounts.json"
    if not accounts_file.is_file():
        return []
    try:
        doc = json.loads(accounts_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out: list[str] = []
    for entry in doc.get("accounts") or []:
        if isinstance(entry, dict) and isinstance(entry.get("number"), str) and entry["number"]:
            out.append(entry["number"])
    return out


def discover_signal_socket(explicit: Path | None = None) -> Path | None:
    """Locate an existing signal-cli JSON-RPC UNIX socket, if a daemon is running."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit)
    env_sock = os.environ.get("SIGNAL_CLI_SOCKET")
    if env_sock:
        candidates.append(Path(env_sock))
    candidates.append(Path.home() / ".local/share/tandem/signal.sock")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        candidates.append(Path(runtime) / "signal-cli.sock")
    for path in candidates:
        if path.is_socket():
            return path
    return None


class _SignalJsonRpcClient:
    """Persistent JSON-RPC 2.0 client over UNIX socket or warm `signal-cli jsonRpc` stdio."""

    def __init__(
        self,
        *,
        binary: str | None,
        account: str | None,
        socket_path: Path | None,
        timeout_s: float = 20.0,
    ) -> None:
        self.binary = binary
        self.account = account
        self.socket_path = socket_path
        self.timeout_s = timeout_s
        self._lock = asyncio.Lock()
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._next_id = 1
        self.notifications: list[dict[str, Any]] = []

    @property
    def connected(self) -> bool:
        if self._writer is None or self._writer.is_closing():
            return False
        if self._proc is not None and self._proc.returncode is not None:
            return False
        return True

    async def _ensure_connected(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self.connected and self._reader is not None and self._writer is not None:
            return self._reader, self._writer
        await self._close_locked()
        sock = self.socket_path if (self.socket_path and self.socket_path.is_socket()) else discover_signal_socket()
        if sock is not None:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(sock)), timeout=self.timeout_s)
            self._reader, self._writer = reader, writer
            return reader, writer
        if not self.binary:
            raise RuntimeError("signal-cli not found (install with `brew install signal-cli` and link your phone)")
        argv = [self.binary]
        if self.account:
            argv.extend(["-a", self.account])
        argv.append("jsonRpc")
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdout is not None and proc.stdin is not None
        self._proc = proc
        self._reader = proc.stdout
        self._writer = proc.stdin
        return self._reader, self._writer

    async def _close_locked(self) -> None:
        writer = self._writer
        proc = self._proc
        self._reader = None
        self._writer = None
        self._proc = None
        if writer is not None:
            with suppress(OSError):
                writer.close()
                await writer.wait_closed()
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                proc.kill()
                with suppress(OSError):
                    await proc.wait()

    async def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Send one JSON-RPC 2.0 request and wait for its matching response."""
        async with self._lock:
            reader, writer = await self._ensure_connected()
            req_id = self._next_id
            self._next_id += 1
            payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": req_id}
            if params:
                payload["params"] = params
            line = (json.dumps(payload) + "\n").encode("utf-8")
            writer.write(line)
            await writer.drain()

            async with asyncio.timeout(self.timeout_s):
                while True:
                    raw = await reader.readline()
                    if not raw:
                        await self._close_locked()
                        raise RuntimeError(f"signal-cli closed connection during {method}")
                    try:
                        msg = json.loads(raw.decode("utf-8", "replace"))
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    # Buffer async incoming receive notifications for `signal recent`.
                    if "method" in msg and "id" not in msg:
                        self.notifications.append(msg)
                        if len(self.notifications) > 100:
                            self.notifications = self.notifications[-100:]
                        continue
                    if msg.get("id") != req_id:
                        continue
                    if "error" in msg and msg["error"] is not None:
                        err = msg["error"]
                        detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                        raise RuntimeError(f"signal-cli {method} failed: {detail}")
                    return msg.get("result")

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()


class SignalProvider:
    """Persistent `signal-cli` JSON-RPC provider with opaque contact/group handles."""

    name = "signal"
    aliases: tuple[str, ...] = ()
    summary = "Signal contacts, groups, recent messages, and sending (signal-cli JSON-RPC)"
    help_text = SIGNAL_HELP

    def __init__(
        self,
        *,
        binary: str | None = None,
        account: str | None = None,
        socket_path: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self.binary = binary or shutil.which("signal-cli")
        self.data_dir = data_dir
        self._explicit_account = account or os.environ.get("SIGNAL_ACCOUNT")
        self.socket_path = socket_path
        self._rpc: _SignalJsonRpcClient | None = None
        self.targets: dict[str, dict[str, Any]] = {}
        self.writes: set[tuple[str, str]] = set()

    def _account(self) -> str | None:
        if self._explicit_account:
            return self._explicit_account
        accounts = discover_signal_accounts(self.data_dir)
        return accounts[0] if accounts else None

    def available(self) -> bool:
        if discover_signal_socket(self.socket_path) is not None:
            return True
        return bool(self.binary) and self._account() is not None

    def begin_request(self) -> None:
        self.writes.clear()

    def _client(self) -> _SignalJsonRpcClient:
        if self._rpc is None:
            self._rpc = _SignalJsonRpcClient(
                binary=self.binary,
                account=self._account(),
                socket_path=self.socket_path,
            )
        return self._rpc

    def _resolve_target(self, handle: str) -> dict[str, Any]:
        entry = self.targets.get(handle)
        if entry is None:
            raise ValueError("List Signal contacts/groups first (signal contacts / groups / recent) and use S1 or G1")
        return entry

    def _index_contacts(self, rows: list[dict[str, Any]], query: str = "") -> list[dict[str, Any]]:
        # Keep existing group handles while refreshing contact handles.
        self.targets = {k: v for k, v in self.targets.items() if not k.startswith("S")}
        q = query.casefold()
        compact: list[dict[str, Any]] = []
        idx = 1
        for row in rows:
            if not isinstance(row, dict):
                continue
            number = str(row.get("number") or "")
            uuid = str(row.get("uuid") or "")
            recipient = number or uuid
            if not recipient:
                continue
            name = (
                str(row.get("name") or "")
                or str((row.get("profile") or {}).get("givenName") or "")
                or str(row.get("nickName") or "")
                or recipient
            ).strip()
            if q and q not in name.casefold() and q not in recipient.casefold():
                continue
            handle = f"S{idx}"
            idx += 1
            self.targets[handle] = {"kind": "contact", "recipient": recipient, "name": name}
            compact.append({"handle": handle, "name": name})
            if len(compact) >= 25:
                break
        return compact

    def _index_groups(self, rows: list[dict[str, Any]], query: str = "") -> list[dict[str, Any]]:
        self.targets = {k: v for k, v in self.targets.items() if not k.startswith("G")}
        q = query.casefold()
        compact: list[dict[str, Any]] = []
        idx = 1
        for row in rows:
            if not isinstance(row, dict):
                continue
            gid = str(row.get("id") or "")
            if not gid:
                continue
            name = str(row.get("name") or gid).strip()
            if q and q not in name.casefold():
                continue
            handle = f"G{idx}"
            idx += 1
            self.targets[handle] = {"kind": "group", "group_id": gid, "name": name}
            compact.append({"handle": handle, "name": name, "members": len(row.get("members") or [])})
            if len(compact) >= 25:
                break
        return compact

    def _register_sender(self, recipient: str, name: str) -> str:
        for handle, entry in self.targets.items():
            if entry.get("kind") == "contact" and entry.get("recipient") == recipient:
                return handle
        idx = 1
        while f"S{idx}" in self.targets:
            idx += 1
        handle = f"S{idx}"
        self.targets[handle] = {"kind": "contact", "recipient": recipient, "name": name}
        return handle

    def confirmation(self, text: str) -> str | None:
        rest = text.removeprefix("signal ").strip()
        if rest.startswith("send "):
            handle, _, body = rest[5:].strip().partition(" ")
            target = self._resolve_target(handle.strip())
            kind = "group" if target["kind"] == "group" else "contact"
            return f"Send Signal message to {kind} {target['name']} ({handle.strip()})?\n\n{body.strip()}"
        return None

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        op, _, arg = text.removeprefix("signal ").strip().partition(" ")
        arg = arg.strip()
        client = self._client()
        account = self._account()

        if op == "status":
            sock = discover_signal_socket(self.socket_path)
            version = await client.call("version")
            return {
                "transport": "socket" if sock is not None else "jsonRpc-stdio",
                "account": account,
                "version": version,
            }

        if op == "contacts":
            params = {"account": account} if account else None
            rows = await client.call("listContacts", params)
            items = rows if isinstance(rows, list) else []
            contacts = self._index_contacts(items, query=arg)
            return {"count": len(contacts), "contacts": contacts}

        if op == "groups":
            params = {"account": account} if account else None
            rows = await client.call("listGroups", params)
            items = rows if isinstance(rows, list) else []
            groups = self._index_groups(items, query=arg)
            return {"count": len(groups), "groups": groups}

        if op == "recent":
            limit = int(arg) if arg.isdigit() else 15
            limit = max(1, min(limit, 30))
            messages: list[dict[str, Any]] = []
            # Drain buffered async notifications first (when daemon/jsonRpc already pushed them).
            for note in client.notifications[-limit:]:
                env = (note.get("params") or {}).get("envelope") if isinstance(note.get("params"), dict) else None
                if not isinstance(env, dict):
                    continue
                data = env.get("dataMessage") or {}
                body = data.get("message")
                if not body:
                    continue
                sender = str(env.get("sourceNumber") or env.get("sourceUuid") or env.get("source") or "")
                sender_name = str(env.get("sourceName") or sender)
                handle = self._register_sender(sender, sender_name) if sender else ""
                messages.append(
                    {
                        "handle": handle,
                        "from": sender_name,
                        "timestamp": env.get("timestamp"),
                        "text": str(body)[:240],
                    }
                )
            return {"count": len(messages), "messages": messages[-limit:]}

        if op == "send":
            handle, _, body = arg.partition(" ")
            handle, body = handle.strip(), body.strip()
            if not handle or not body:
                raise ValueError("signal send requires: S1|G1 Message text")
            target = self._resolve_target(handle)
            target_id = target.get("group_id") or target.get("recipient") or ""
            key = (str(target_id), body)
            if key in self.writes:
                raise ValueError("Repeated Signal send")
            self.writes.add(key)
            params: dict[str, Any] = {"message": body}
            if account:
                params["account"] = account
            if target["kind"] == "group":
                params["groupId"] = target["group_id"]
            else:
                params["recipient"] = [target["recipient"]]
            res = await client.call("send", params)
            return {"sent": True, "to": target["name"], "handle": handle, "result": res}

        raise ValueError("Unsupported Signal operation")

    async def close(self) -> None:
        client = self._rpc
        self._rpc = None
        if client is not None:
            await client.close()


def _main(argv: list[str]) -> int:
    prov = SignalProvider()
    sock = discover_signal_socket()
    accounts = discover_signal_accounts()
    info = {
        "available": prov.available(),
        "signal_cli_binary": prov.binary,
        "socket": str(sock) if sock else None,
        "accounts": len(accounts),
        "signal_desktop_installed": bool(shutil.which("signal-desktop")),
        "setup_hint": None
        if prov.available()
        else "Install signal-cli (`brew install signal-cli`) and link once (`signal-cli link -n Tandem`).",
    }
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
