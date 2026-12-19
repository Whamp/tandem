"""Native desktop app providers for Tandem (Done, Calendar, Email, Spotify/MPRIS).

Each provider exposes a tiny human-readable command surface (loaded on demand via
`native "help <app>"`) backed by fast local APIs, persistent MCP sessions, or D-Bus,
avoiding raw MCP tool schema bloat in the planner's context window.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import shutil
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from tandem.mcp_client import PersistentMcpClient
from tandem.omarchy import command


def load_provider_config(home: Path | None = None) -> dict[str, Any]:
    """Load optional machine-local provider settings from `~/.config/tandem/providers.json`."""
    if home is not None:
        path = home / ".config/tandem/providers.json"
    else:
        env_path = os.environ.get("TANDEM_PROVIDERS_CONFIG", "").strip()
        path = Path(env_path).expanduser() if env_path else (Path.home() / ".config/tandem/providers.json")
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _expand_path(value: str | Path, home: Path | None = None) -> Path:
    text = str(value)
    if home is not None and text == "~":
        return home
    if home is not None and text.startswith("~/"):
        return home / text[2:]
    return Path(text).expanduser()


def _resolve_executable(value: str | Path, home: Path | None = None) -> Path | None:
    text = str(value).strip()
    if not text:
        return None
    if "/" not in text and "\\" not in text and not text.startswith("~"):
        found = shutil.which(text)
        return Path(found) if found else None
    return _expand_path(text, home=home)


# ---------------------------------------------------------------------------
# Done (Local task app at http://127.0.0.1:4777)
# ---------------------------------------------------------------------------

DONE_HELP = """Done (Local task cards via local HTTP API). Write ONE command:
native "done open"                        (inbox summary + open cards, assigns handles D1, D2...)
native "done list for-you"                (views: for-you, agent, later, done)
native "done list query | search words"   (search open and closed cards)
native "done show D1"                     (read full card blocks and recent comments)
native "done add Title | Why it matters"  (create a card; requires user confirmation)
native "done comment D1 Note text"        (post a comment on a card; requires confirmation)
native "done complete D1 Summary of work" (mark a card done; requires confirmation)"""


class DoneProvider:
    """Persistent HTTP client for the local Done app server (http://127.0.0.1:4777)."""

    name = "done"
    aliases: tuple[str, ...] = ()
    summary = "Local task cards (Done HTTP API)"
    help_text = DONE_HELP

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token_path: Path | None = None,
        home: Path | None = None,
    ) -> None:
        cfg = load_provider_config(home=home).get("done")
        done_cfg = cfg if isinstance(cfg, dict) else {}
        root = home or Path.home()
        raw_url = base_url or os.environ.get("DONE_URL") or done_cfg.get("url") or "http://127.0.0.1:4777"
        self.base_url = str(raw_url).rstrip("/")
        if token_path is not None:
            self.token_path = token_path
        elif os.environ.get("TANDEM_DONE_TOKEN_PATH"):
            self.token_path = _expand_path(os.environ["TANDEM_DONE_TOKEN_PATH"], home=home)
        elif done_cfg.get("token_path"):
            self.token_path = _expand_path(done_cfg["token_path"], home=home)
        else:
            self.token_path = root / ".config/tandem/done-token"
        self._http: httpx.AsyncClient | None = None
        self.cards: dict[str, dict[str, Any]] = {}
        self.writes: set[tuple[str, str, str]] = set()

    def available(self) -> bool:
        return self.token_path.is_file()

    def begin_request(self) -> None:
        self.writes.clear()

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            token = self.token_path.read_text(encoding="utf-8").strip()
            self._http = httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {token}", "Done-From": "Tandem"},
                limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
                timeout=10.0,
            )
        return self._http

    async def _api(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = await self._client().request(method, path, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"Done API {resp.status_code}: {resp.text[:240]}")
        data = resp.json()
        return data if isinstance(data, dict) else {"result": data}

    def _resolve_card(self, handle: str) -> dict[str, Any]:
        if handle in self.cards:
            return self.cards[handle]
        raise ValueError("List Done cards first (done open / done list) and use a handle like D1")

    def confirmation(self, text: str) -> str | None:
        rest = text.removeprefix("done ").strip()
        if rest.startswith("add "):
            title, _, why = rest[4:].partition("|")
            return f"Add Done card?\n\nTitle: {title.strip()}\nWhy: {why.strip() or '(none)'}"
        if rest.startswith("comment "):
            handle, _, note = rest[8:].partition(" ")
            card = self._resolve_card(handle.strip())
            return f"Comment on Done card {card['title']} ({handle.strip()})?\n\n{note.strip()}"
        if rest.startswith("complete "):
            handle, _, note = rest[9:].partition(" ")
            card = self._resolve_card(handle.strip())
            return f"Mark Done card complete: {card['title']} ({handle.strip()})?\n\n{note.strip()}"
        return None

    def _compact_cards(self, items: list[dict[str, Any]], *, limit: int = 25) -> list[dict[str, Any]]:
        self.cards.clear()
        rows: list[dict[str, Any]] = []
        for item in items[:limit]:
            handle = f"D{len(self.cards) + 1}"
            self.cards[handle] = {"id": item["id"], "title": item.get("title", "")}
            rows.append(
                {
                    "handle": handle,
                    "title": item.get("title", ""),
                    "turn": item.get("turn"),
                    "due": item.get("due"),
                    "why": (item.get("why") or "")[:120],
                    "status": item.get("status"),
                }
            )
        return rows

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        op, _, arg = text.removeprefix("done ").strip().partition(" ")
        arg = arg.strip()
        if op == "up":
            return await self._api("GET", "/api/me")
        if op == "open":
            inbox = await self._api("GET", "/api/inbox")
            open_res = await self._api("GET", "/api/items?status=open&limit=200")
            items = open_res.get("items") or []
            return {
                "open_count": len(items),
                "inbox_events": len(inbox.get("events") or []),
                "cards": self._compact_cards(items),
            }
        if op == "inbox":
            box = await self._api("GET", "/api/inbox")
            events = (box.get("events") or [])[:15]
            return {"count": len(box.get("events") or []), "events": events}
        if op == "list":
            views = {"for-you": "owner", "agent": "agent", "later": "later", "done": "done"}
            if "|" in arg:
                _, _, q = arg.partition("|")
                query = urllib.parse.urlencode({"q": q.strip(), "limit": 50})
                res = await self._api("GET", f"/api/items?{query}")
            elif arg in views:
                res = await self._api("GET", f"/api/items?view={views[arg]}&limit=200")
            elif arg:
                query = urllib.parse.urlencode({"q": arg, "limit": 50})
                res = await self._api("GET", f"/api/items?{query}")
            else:
                res = await self._api("GET", "/api/items?status=open&limit=200")
            items = res.get("items") or []
            return {"count": len(items), "cards": self._compact_cards(items)}
        if op == "show":
            card = self._resolve_card(arg)
            detail = await self._api("GET", f"/api/items/{card['id']}")
            item = detail.get("item") or {}
            thread = (detail.get("thread") or [])[-6:]
            return {
                "handle": arg,
                "title": item.get("title"),
                "status": item.get("status"),
                "turn": item.get("turn"),
                "due": item.get("due"),
                "why": item.get("why"),
                "blocks": item.get("blocks", [])[:12],
                "recent_comments": thread,
            }
        if op == "add":
            title, _, why = arg.partition("|")
            title, why = title.strip(), why.strip()
            if not title:
                raise ValueError("done add requires: Title | Why it matters")
            key = ("add", title, why)
            if key in self.writes:
                raise ValueError("Repeated Done add")
            self.writes.add(key)
            body: dict[str, Any] = {"title": title, "turn": "owner"}
            if why:
                body["why"] = why[:160]
            created = (await self._api("POST", "/api/items", body)).get("item") or {}
            return {"created": True, "id": created.get("id"), "title": created.get("title")}
        if op == "comment":
            handle, _, note = arg.partition(" ")
            note = note.strip()
            if not note:
                raise ValueError("done comment requires: D1 Note text")
            card = self._resolve_card(handle.strip())
            key = ("comment", card["id"], note)
            if key in self.writes:
                raise ValueError("Repeated Done comment")
            self.writes.add(key)
            await self._api("POST", f"/api/items/{card['id']}/comments", {"text": note})
            return {"commented": True, "title": card["title"]}
        if op == "complete":
            handle, _, note = arg.partition(" ")
            note = note.strip() or "Completed via Tandem"
            card = self._resolve_card(handle.strip())
            key = ("complete", card["id"], note)
            if key in self.writes:
                raise ValueError("Repeated Done complete")
            self.writes.add(key)
            await self._api("PATCH", f"/api/items/{card['id']}", {"status": "done", "did": note})
            return {"completed": True, "title": card["title"]}
        raise ValueError("Unsupported Done operation")

    async def close(self) -> None:
        client = self._http
        self._http = None
        if client is not None:
            await client.aclose()


# ---------------------------------------------------------------------------
# Calendar (parallel Google Calendar reads via gog)
# ---------------------------------------------------------------------------

CALENDAR_HELP = """Google Calendar schedule via `gog`. Write ONE command:
native "calendar today"                       (all events today, with times)
native "calendar week"                        (next 7 days across all configured calendars)
native "calendar days 2026-12-18 2026-12-25"  (custom ISO date range)
native "calendar search dentist"              (search next 90 days by title/location)
native "calendar add 2026-12-20 14:00 15:00 | Dentist"  (create event; requires confirmation)"""

DEFAULT_CALENDARS: dict[str, str] = {}


class CalendarProvider:
    """Reads configured Google Calendars concurrently through `gog`."""

    name = "calendar"
    aliases: tuple[str, ...] = ()
    summary = "Google Calendar schedule via gog"
    help_text = CALENDAR_HELP

    def __init__(
        self,
        *,
        gog_bin: Path | None = None,
        account: str | None = None,
        calendars: dict[str, str] | None = None,
        default_calendar: str | None = None,
        home: Path | None = None,
    ) -> None:
        cfg = load_provider_config(home=home).get("calendar")
        cal_cfg = cfg if isinstance(cfg, dict) else {}
        if gog_bin is not None:
            self.gog_bin: Path | None = gog_bin
        elif os.environ.get("TANDEM_GOG_BIN"):
            self.gog_bin = _resolve_executable(os.environ["TANDEM_GOG_BIN"], home=home)
        elif cal_cfg.get("gog_bin"):
            self.gog_bin = _resolve_executable(cal_cfg["gog_bin"], home=home)
        else:
            found_gog = shutil.which("gog")
            self.gog_bin = Path(found_gog) if found_gog else None

        if account is not None:
            self.account = account
        elif os.environ.get("TANDEM_CALENDAR_ACCOUNT"):
            self.account = os.environ["TANDEM_CALENDAR_ACCOUNT"]
        else:
            self.account = str(cal_cfg.get("account") or "")

        cfg_calendars = cal_cfg.get("calendars")
        if calendars is not None:
            self.calendars = dict(calendars)
        elif isinstance(cfg_calendars, dict) and cfg_calendars:
            self.calendars = {str(k): str(v) for k, v in cfg_calendars.items()}
        elif self.account:
            self.calendars = {"primary": "primary"}
        else:
            self.calendars = dict(DEFAULT_CALENDARS)

        self.default_calendar = str(default_calendar or cal_cfg.get("default_calendar") or "primary")
        self.writes: set[tuple[str, str, str, str]] = set()

    def available(self) -> bool:
        return bool(self.gog_bin and self.gog_bin.is_file() and os.access(self.gog_bin, os.X_OK) and self.calendars)

    def begin_request(self) -> None:
        self.writes.clear()

    def confirmation(self, text: str) -> str | None:
        rest = text.removeprefix("calendar ").strip()
        if rest.startswith("add "):
            when, _, title = rest[4:].partition("|")
            return f"Create Google Calendar event?\n\nTitle: {title.strip()}\nWhen: {when.strip()}"
        return None

    async def _fetch_calendar(self, label: str, cid: str, start: dt.date, end: dt.date) -> list[dict[str, Any]]:
        argv = [str(self.gog_bin)]
        if self.account:
            argv.extend(["--account", self.account])
        argv.extend(
            [
                "--readonly",
                "--no-input",
                "calendar",
                "events",
                cid,
                "--from",
                start.isoformat(),
                "--to",
                (end + dt.timedelta(days=1)).isoformat(),
                "--max",
                "250",
                "--json",
            ]
        )
        raw = await command(*argv)
        parsed = json.loads(raw)
        events: list[dict[str, Any]] = []
        for ev in parsed.get("events") or []:
            st = ev.get("start") or {}
            en = ev.get("end") or {}
            start_str = st.get("dateTime") or st.get("date") or ""
            end_str = en.get("dateTime") or en.get("date") or ""
            events.append(
                {
                    "calendar": label,
                    "title": ev.get("summary") or "(untitled)",
                    "start": start_str,
                    "end": end_str,
                    "all_day": "date" in st and "dateTime" not in st,
                    "location": (ev.get("location") or "")[:80],
                }
            )
        return events

    async def _fetch_range(self, start: dt.date, end: dt.date) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            *(self._fetch_calendar(label, cid, start, end) for label, cid in self.calendars.items()),
            return_exceptions=True,
        )
        merged: list[dict[str, Any]] = []
        for res in results:
            if isinstance(res, list):
                merged.extend(res)
        merged.sort(key=lambda e: (e["start"], e["calendar"], e["title"]))
        return merged

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        op, _, arg = text.removeprefix("calendar ").strip().partition(" ")
        arg = arg.strip()
        today = dt.datetime.now().astimezone().date()

        if op == "today":
            events = await self._fetch_range(today, today)
            return {"from": today.isoformat(), "to": today.isoformat(), "count": len(events), "events": events[:40]}
        if op == "week":
            end = today + dt.timedelta(days=6)
            events = await self._fetch_range(today, end)
            return {"from": today.isoformat(), "to": end.isoformat(), "count": len(events), "events": events[:60]}
        if op == "days":
            parts = arg.split()
            if len(parts) == 1:
                start = end = dt.date.fromisoformat(parts[0])
            elif len(parts) == 2:
                start, end = dt.date.fromisoformat(parts[0]), dt.date.fromisoformat(parts[1])
            else:
                raise ValueError("calendar days requires YYYY-MM-DD [YYYY-MM-DD]")
            events = await self._fetch_range(start, end)
            return {"from": start.isoformat(), "to": end.isoformat(), "count": len(events), "events": events[:60]}
        if op == "search":
            query = arg.casefold()
            if not query:
                raise ValueError("calendar search requires search words")
            end = today + dt.timedelta(days=90)
            events = await self._fetch_range(today, end)
            hits = [e for e in events if query in e["title"].casefold() or query in e["location"].casefold()]
            return {"query": arg, "count": len(hits), "events": hits[:30]}
        if op == "add":
            when_str, _, title = arg.partition("|")
            title = title.strip()
            parts = when_str.strip().split()
            if not title or len(parts) not in (1, 3):
                raise ValueError("calendar add requires: YYYY-MM-DD [HH:MM HH:MM] | Event title")
            day = dt.date.fromisoformat(parts[0])
            if len(parts) == 3:
                start_iso = f"{day.isoformat()}T{parts[1]}:00"
                end_iso = f"{day.isoformat()}T{parts[2]}:00"
            else:
                start_iso = day.isoformat()
                end_iso = (day + dt.timedelta(days=1)).isoformat()
            key = (day.isoformat(), start_iso, end_iso, title)
            if key in self.writes:
                raise ValueError("Repeated calendar add")
            self.writes.add(key)
            cid = self.calendars.get(self.default_calendar) or next(
                iter(self.calendars.values()), self.account or "primary"
            )
            argv = [str(self.gog_bin)]
            if self.account:
                argv.extend(["--account", self.account])
            argv.extend(
                [
                    "--no-input",
                    "calendar",
                    "create",
                    cid,
                    "--summary",
                    title,
                    "--from",
                    start_iso,
                    "--to",
                    end_iso,
                    "--json",
                ]
            )
            raw = await command(*argv)
            created = json.loads(raw) if raw.startswith("{") else {"raw": raw}
            return {"created": True, "title": title, "start": start_iso, "end": end_iso, "event": created}
        raise ValueError("Unsupported Calendar operation")

    async def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Email (persistent msgvault MCP covering Gmail + Proton Mail)
# ---------------------------------------------------------------------------

EMAIL_HELP = """Email archive (Gmail + Proton Mail via persistent msgvault MCP). Write ONE command:
native "email recent"                (10 newest emails, assigns handles E1, E2...)
native "email search from:alex"       (search across subjects, senders, and bodies)
native "email read E1"               (read full email body for a handle from recent/search)
native "email stats"                 (mailbox counts and archive summary)
Read-only: never sends or deletes mail."""


class EmailProvider:
    """Persistent stdio MCP client backed by `msgvault mcp` (Gmail + Proton Mail)."""

    name = "email"
    aliases: tuple[str, ...] = ("mail",)
    summary = "Gmail and Proton Mail search and reading (msgvault)"
    help_text = EMAIL_HELP

    def __init__(self, *, msgvault_home: Path | None = None, binary: str | None = None) -> None:
        self.msgvault_home = msgvault_home or Path(
            os.environ.get("MSGVAULT_PERSONAL_HOME") or Path.home() / ".msgvault"
        )
        self.binary = binary or shutil.which("msgvault")
        self._mcp: PersistentMcpClient | None = None
        self.messages: dict[str, dict[str, Any]] = {}

    def available(self) -> bool:
        return bool(self.binary) and self.msgvault_home.is_dir()

    def begin_request(self) -> None:
        return None

    def confirmation(self, text: str) -> str | None:
        return None

    def _client(self) -> PersistentMcpClient:
        if self._mcp is None:
            if not self.binary:
                raise RuntimeError("msgvault binary not found")
            env = {**os.environ, "MSGVAULT_HOME": str(self.msgvault_home)}
            ca = self.msgvault_home / "proton-bridge-ca-bundle.pem"
            if ca.is_file():
                env["SSL_CERT_FILE"] = str(ca)
            self._mcp = PersistentMcpClient.from_stdio([self.binary, "mcp"], env=env, label="msgvault-mcp")
        return self._mcp

    def _index_messages(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self.messages.clear()
        compact: list[dict[str, Any]] = []
        for row in rows[:15]:
            msg_id = row.get("id") or row.get("message_id")
            if msg_id is None:
                continue
            handle = f"E{len(self.messages) + 1}"
            self.messages[handle] = {"id": msg_id, "subject": row.get("subject", "")}
            compact.append(
                {
                    "handle": handle,
                    "from": row.get("from") or row.get("sender") or "",
                    "subject": (row.get("subject") or "")[:120],
                    "date": row.get("date") or row.get("sent_at") or "",
                    "snippet": (row.get("snippet") or "")[:160],
                }
            )
        return compact

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        stripped = text.removeprefix("email ").removeprefix("mail ").strip()
        op, _, arg = stripped.partition(" ")
        arg = arg.strip()
        client = self._client()

        if op == "stats":
            return await client.call_tool("get_stats", {})
        if op == "recent":
            limit = int(arg) if arg.isdigit() else 10
            limit = max(1, min(limit, 25))
            res = await client.call_tool("list_messages", {"limit": limit})
            rows = res.get("data") or res.get("messages") or []
            return {"count": len(rows), "messages": self._index_messages(rows)}
        if op == "search":
            if not arg:
                raise ValueError("email search requires a query")
            res = await client.call_tool("search_messages", {"query": arg, "limit": 12})
            rows = res.get("data") or res.get("messages") or res.get("results") or []
            return {"query": arg, "count": len(rows), "messages": self._index_messages(rows)}
        if op == "read":
            target = self.messages.get(arg)
            if target is None:
                raise ValueError("List or search email first and use a handle like E1")
            res = await client.call_tool("get_message", {"id": target["id"]})
            body = str(res.get("body_text") or res.get("body") or res.get("snippet") or "")
            return {
                "handle": arg,
                "from": res.get("from") or res.get("sender") or "",
                "to": res.get("to") or "",
                "date": res.get("date") or res.get("sent_at") or "",
                "subject": res.get("subject") or target["subject"],
                "body": body[:2000],
            }
        raise ValueError("Unsupported Email operation")

    async def close(self) -> None:
        client = self._mcp
        self._mcp = None
        if client is not None:
            await client.close()


# ---------------------------------------------------------------------------
# Spotify / Media (MPRIS2 over D-Bus via busctl --user)
# ---------------------------------------------------------------------------

SPOTIFY_HELP = """Spotify and local desktop media playback (MPRIS2 over D-Bus). Write ONE command:
native "spotify status"   (currently playing track, artist, album, and play/pause state)
native "spotify play"     (resume playback)
native "spotify pause"    (pause playback)
native "spotify toggle"   (toggle play/pause)
native "spotify next"     (next track)
native "spotify prev"     (previous track)"""


class SpotifyProvider:
    """Sub-5 ms MPRIS2 media controller over user D-Bus (`busctl --user`)."""

    name = "spotify"
    aliases: tuple[str, ...] = ("media",)
    summary = "Spotify and desktop media playback control (MPRIS D-Bus)"
    help_text = SPOTIFY_HELP

    def __init__(self, *, busctl_bin: str | None = None) -> None:
        self.busctl = busctl_bin or shutil.which("busctl")

    def available(self) -> bool:
        return bool(self.busctl)

    def begin_request(self) -> None:
        return None

    def confirmation(self, text: str) -> str | None:
        return None

    async def _list_players(self) -> list[str]:
        assert self.busctl is not None
        out = await command(self.busctl, "--user", "list", "--no-legend")
        players = [line.split()[0] for line in out.splitlines() if line.startswith("org.mpris.MediaPlayer2.")]
        # Prefer Spotify when present, then any actively Playing player, then the rest.
        players.sort(key=lambda p: (0 if ".spotify" in p.casefold() else 1, p))
        return players

    async def _get_prop(self, service: str, prop: str) -> Any:
        assert self.busctl is not None
        raw = await command(
            self.busctl,
            "--user",
            "--json=short",
            "get-property",
            service,
            "/org/mpris/MediaPlayer2",
            "org.mpris.MediaPlayer2.Player",
            prop,
        )
        return json.loads(raw).get("data")

    async def _pick_player(self, prefer_spotify: bool) -> str:
        players = await self._list_players()
        if not players:
            raise RuntimeError("No MPRIS media player is running (open Spotify or play media in Chromium)")
        if prefer_spotify:
            for p in players:
                if ".spotify" in p.casefold():
                    return p
        # Prefer a player currently Playing, then Paused, else first.
        statuses: list[tuple[int, str]] = []
        for p in players:
            try:
                st = str(await self._get_prop(p, "PlaybackStatus"))
            except (RuntimeError, ValueError, OSError):
                st = ""
            rank = 0 if st == "Playing" else (1 if st == "Paused" else 2)
            statuses.append((rank, p))
        statuses.sort()
        return statuses[0][1]

    @staticmethod
    def _extract_metadata(meta: Any) -> dict[str, Any]:
        if not isinstance(meta, dict):
            return {}
        out: dict[str, Any] = {}
        for src, dst in (
            ("xesam:title", "title"),
            ("xesam:artist", "artist"),
            ("xesam:album", "album"),
        ):
            entry = meta.get(src)
            val = entry.get("data") if isinstance(entry, dict) else entry
            if isinstance(val, list):
                val = ", ".join(str(x) for x in val if x)
            if val:
                out[dst] = str(val)
        return out

    async def _player_status(self, service: str) -> dict[str, Any]:
        status, meta = await asyncio.gather(
            self._get_prop(service, "PlaybackStatus"),
            self._get_prop(service, "Metadata"),
            return_exceptions=True,
        )
        return {
            "player": service.removeprefix("org.mpris.MediaPlayer2."),
            "playback_status": status if isinstance(status, str) else "Unknown",
            **self._extract_metadata(meta if not isinstance(meta, Exception) else {}),
        }

    async def execute(self, text: str, stop: Any) -> dict[str, Any]:
        if stop.stopped:
            raise RuntimeError("Stopped")
        assert self.busctl is not None
        prefer_spotify = text.startswith("spotify ")
        op = text.removeprefix("spotify ").removeprefix("media ").strip().split()[0]
        service = await self._pick_player(prefer_spotify)
        method_map = {
            "play": "Play",
            "pause": "Pause",
            "toggle": "PlayPause",
            "next": "Next",
            "prev": "Previous",
        }
        if op == "status":
            return await self._player_status(service)
        method = method_map.get(op)
        if not method:
            raise ValueError("Unsupported Spotify/media operation")
        await command(
            self.busctl,
            "--user",
            "call",
            service,
            "/org/mpris/MediaPlayer2",
            "org.mpris.MediaPlayer2.Player",
            method,
        )
        return {"action": op, **(await self._player_status(service))}

    async def close(self) -> None:
        return None
