"""Offline tests for NativeHub, progressive disclosure, safety gates, and app providers."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from freefall.commands import Command, parse_line
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame
from tandem import native_apps, t3
from tandem.native_hub import NativeHub


def test_parse_line_and_safety_gate_classify_native_tiers() -> None:
    gate = SafetyGate()
    frame = Frame(b"", 100, 100, 0.0)

    # Disallowed / shell-like native commands fail at parse time.
    assert not isinstance(parse_line('native "shell rm -rf /"'), Command)
    assert not isinstance(parse_line('native "unknown do thing"'), Command)

    allow_lines = [
        'native "help done"',
        'native "t3 projects"',
        'native "t3 list Tandem"',
        'native "done open"',
        'native "done inbox"',
        'native "done list for-you"',
        'native "done show D1"',
        'native "calendar today"',
        'native "calendar week"',
        'native "calendar days 2026-12-18 2026-12-20"',
        'native "calendar search dentist"',
        'native "email recent"',
        'native "email search from:alex"',
        'native "email read E1"',
        'native "spotify status"',
        'native "spotify pause"',
        'native "media next"',
    ]
    for raw in allow_lines:
        cmd = parse_line(raw)
        assert isinstance(cmd, Command), f"expected Command for {raw}"
        v = gate.rule_check(cmd)
        assert v is not None and v.action == "allow", f"expected allow for {raw}, got {v}"

    confirm_lines = [
        'native "t3 send T1 hello"',
        'native "t3 start Tandem | fix bug"',
        'native "done add Buy milk | Out of milk"',
        'native "done comment D1 Called today"',
        'native "done complete D1 Finished"',
        'native "calendar add 2026-12-20 14:00 15:00 | Dentist"',
    ]
    for raw in confirm_lines:
        cmd = parse_line(raw)
        assert isinstance(cmd, Command), f"expected Command for {raw}"
        v = gate.rule_check(cmd)
        assert v is not None and v.action == "confirm", f"expected confirm for {raw}, got {v}"

    deny_lines = [
        'native "done delete D1"',
        'native "email send alex@example.com hi"',
        'native "calendar delete 123"',
        'native "spotify shell ls"',
    ]
    for raw in deny_lines:
        cmd = parse_line(raw)
        assert isinstance(cmd, Command), f"expected Command for {raw}"
        v = gate.rule_check(cmd)
        assert v is not None and v.action == "deny", f"expected deny for {raw}, got {v}"
    assert frame.width == 100


def test_progressive_disclosure_catalog_stays_compact_and_loads_help_on_demand(tmp_path: Path) -> None:
    tok = tmp_path / "done_token"
    tok.write_text("tok")
    done_p = native_apps.DoneProvider(token_path=tok)
    spotify_p = native_apps.SpotifyProvider(busctl_bin="/bin/true")
    t3_c = t3.T3Code()
    t3_c.binary = None
    t3_c.bridge = None
    t3_c.http_url = None
    hub = NativeHub(t3_client=t3_c, providers=[done_p, spotify_p])

    hint = hub.planner_hint()
    assert len(hint) < 500
    assert "- done:" in hint
    assert "- spotify:" in hint
    # Detailed command syntax is NOT dumped into the static prompt.
    assert "done comment D1" not in hint
    assert "spotify toggle" not in hint

    async def run() -> None:
        stop = KillSwitch()
        help_res = await hub.execute("help done", stop)
        assert help_res["app"] == "done"
        assert "done comment D1" in help_res["commands"]
        help_media = await hub.execute("help media", stop)
        assert help_media["app"] == "spotify"
        assert "spotify toggle" in help_media["commands"]
        await hub.close()

    asyncio.run(run())


def test_done_provider_reads_handles_and_confirmations(tmp_path: Path) -> None:
    tok = tmp_path / "token"
    tok.write_text("secret-token")
    done_p = native_apps.DoneProvider(base_url="http://127.0.0.1:4777", token_path=tok)
    stop = KillSwitch()

    fake_api = AsyncMock(
        side_effect=[
            {"events": [{"seq": 1}]},
            {
                "items": [
                    {"id": "card-99", "title": "Renew passport", "turn": "owner", "due": "2027-01-10", "why": "Trip"}
                ]
            },
            {"item": {"id": "card-99", "title": "Renew passport", "status": "open", "blocks": []}, "thread": []},
            {"item": {"id": "card-100", "title": "Call dentist"}},
        ]
    )

    async def run() -> None:
        with patch.object(done_p, "_api", fake_api):
            opened = await done_p.execute("done open", stop)
            assert opened["open_count"] == 1
            assert opened["cards"][0]["handle"] == "D1"

            detail = await done_p.execute("done show D1", stop)
            assert detail["title"] == "Renew passport"

            conf = done_p.confirmation("done comment D1 Sent form")
            assert conf is not None and "Renew passport" in conf and "Sent form" in conf

            added = await done_p.execute("done add Call dentist | Book cleaning", stop)
            assert added["created"] is True and added["title"] == "Call dentist"
            with pytest.raises(ValueError, match="Repeated"):
                await done_p.execute("done add Call dentist | Book cleaning", stop)

            with pytest.raises(ValueError, match="List Done cards first"):
                await done_p.execute("done show D99", stop)

    asyncio.run(run())


def test_calendar_provider_merges_and_sorts_parallel_calendars(tmp_path: Path) -> None:
    fake_gog = tmp_path / "gog-workspace"
    fake_gog.write_text("#!/bin/sh\n")
    fake_gog.chmod(0o755)
    cal = native_apps.CalendarProvider(
        gog_bin=fake_gog,
        account="user@example.com",
        calendars={"family": "family@example.com", "work": "work@example.com"},
    )
    stop = KillSwitch()

    async def fake_cmd(*args: str) -> str:
        cid = args[args.index("events") + 1]
        if cid == "family@example.com":
            return json.dumps(
                {"events": [{"summary": "School pickup", "start": {"dateTime": "2026-12-18T15:00:00-08:00"}}]}
            )
        return json.dumps(
            {"events": [{"summary": "Morning standup", "start": {"dateTime": "2026-12-18T09:00:00-08:00"}}]}
        )

    async def run() -> None:
        with patch.object(native_apps, "command", side_effect=fake_cmd):
            res = await cal.execute("calendar days 2026-12-18", stop)
            assert res["count"] == 2
            assert [e["title"] for e in res["events"]] == ["Morning standup", "School pickup"]
            conf = cal.confirmation("calendar add 2026-12-20 14:00 15:00 | Dentist")
            assert conf is not None and "Dentist" in conf

    asyncio.run(run())


def test_email_provider_uses_persistent_mcp_and_opaque_handles(tmp_path: Path) -> None:
    mv_home = tmp_path / "msgvault"
    mv_home.mkdir()
    email_p = native_apps.EmailProvider(msgvault_home=mv_home, binary="/bin/true")
    fake_mcp = AsyncMock()
    fake_mcp.call_tool.side_effect = [
        {"data": [{"id": 42, "from": "alex@example.com", "subject": "Dinner plans", "snippet": "Tacos tonight?"}]},
        {"id": 42, "from": "alex@example.com", "subject": "Dinner plans", "body_text": "Let's do tacos at 6."},
    ]
    email_p._mcp = fake_mcp
    stop = KillSwitch()

    async def run() -> None:
        res = await email_p.execute("email search tacos", stop)
        assert res["count"] == 1
        assert res["messages"][0]["handle"] == "E1"
        body = await email_p.execute("email read E1", stop)
        assert "tacos at 6" in body["body"]
        with pytest.raises(ValueError, match="handle like E1"):
            await email_p.execute("email read E9", stop)

    asyncio.run(run())


def test_spotify_provider_prefers_spotify_mpris_and_controls_playback() -> None:
    sp = native_apps.SpotifyProvider(busctl_bin="/usr/bin/busctl")
    stop = KillSwitch()
    calls: list[tuple[str, ...]] = []

    async def fake_cmd(*args: str) -> str:
        calls.append(args)
        if "list" in args:
            return (
                "org.mpris.MediaPlayer2.chromium.instance1 100 chromium user -\n"
                "org.mpris.MediaPlayer2.spotify 200 spotify user -\n"
            )
        if "get-property" in args:
            if args[-1] == "PlaybackStatus":
                return json.dumps({"type": "s", "data": "Playing"})
            return json.dumps(
                {
                    "type": "a{sv}",
                    "data": {
                        "xesam:title": {"type": "s", "data": "Time"},
                        "xesam:artist": {"type": "as", "data": ["Pink Floyd"]},
                    },
                }
            )
        return ""

    async def run() -> None:
        with patch.object(native_apps, "command", side_effect=fake_cmd):
            st = await sp.execute("spotify status", stop)
            assert st["player"] == "spotify"
            assert st["playback_status"] == "Playing"
            assert st["title"] == "Time"
            assert st["artist"] == "Pink Floyd"

            paused = await sp.execute("spotify pause", stop)
            assert paused["action"] == "pause"
            assert any("Pause" in c and "org.mpris.MediaPlayer2.spotify" in c for c in calls)

    asyncio.run(run())


def test_providers_load_local_config_and_stay_unavailable_when_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_home = tmp_path / "empty"
    empty_home.mkdir()
    monkeypatch.delenv("TANDEM_PROVIDERS_CONFIG", raising=False)
    monkeypatch.delenv("DONE_URL", raising=False)
    monkeypatch.delenv("TANDEM_DONE_TOKEN_PATH", raising=False)
    monkeypatch.delenv("TANDEM_GOG_BIN", raising=False)
    monkeypatch.delenv("TANDEM_CALENDAR_ACCOUNT", raising=False)

    done_unconfigured = native_apps.DoneProvider(home=empty_home)
    cal_unconfigured = native_apps.CalendarProvider(home=empty_home)
    assert done_unconfigured.available() is False
    assert cal_unconfigured.available() is False

    cfg_home = tmp_path / "configured"
    cfg_dir = cfg_home / ".config/tandem"
    cfg_dir.mkdir(parents=True)
    tok = cfg_home / "custom/done-token"
    tok.parent.mkdir(parents=True)
    tok.write_text("tok")
    gog = cfg_home / "bin/gog-custom"
    gog.parent.mkdir(parents=True)
    gog.write_text("#!/bin/sh\n")
    gog.chmod(0o755)
    (cfg_dir / "providers.json").write_text(
        json.dumps(
            {
                "done": {"url": "http://127.0.0.1:4999", "token_path": "~/custom/done-token"},
                "calendar": {
                    "gog_bin": "~/bin/gog-custom",
                    "account": "user@example.com",
                    "default_calendar": "team",
                    "calendars": {"team": "team@example.com"},
                },
            }
        )
    )

    # Explicit home wins over TANDEM_PROVIDERS_CONFIG, and bare command names resolve via PATH.
    other_cfg = tmp_path / "other-providers.json"
    other_cfg.write_text(json.dumps({"done": {"url": "http://127.0.0.1:9999"}}))
    monkeypatch.setenv("TANDEM_PROVIDERS_CONFIG", str(other_cfg))
    assert native_apps.load_provider_config(home=cfg_home)["done"]["url"] == "http://127.0.0.1:4999"

    path_bin = tmp_path / "path-bin"
    path_bin.mkdir()
    gog_on_path = path_bin / "gog"
    gog_on_path.write_text("#!/bin/sh\n")
    gog_on_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(path_bin))
    (cfg_dir / "providers.json").write_text(
        json.dumps(
            {
                "done": {"url": "http://127.0.0.1:4999", "token_path": "~/custom/done-token"},
                "calendar": {
                    "gog_bin": "gog",
                    "account": "user@example.com",
                    "default_calendar": "team",
                    "calendars": {"team": "team@example.com"},
                },
            }
        )
    )
    done_cfg = native_apps.DoneProvider(home=cfg_home)
    cal_cfg = native_apps.CalendarProvider(home=cfg_home)
    assert done_cfg.available() is True
    assert done_cfg.base_url == "http://127.0.0.1:4999"
    assert done_cfg.token_path == tok
    assert cal_cfg.available() is True
    assert cal_cfg.gog_bin == gog_on_path
    assert cal_cfg.account == "user@example.com"
    assert cal_cfg.default_calendar == "team"
    assert cal_cfg.calendars == {"team": "team@example.com"}

    # Restoring the non-bare path assertions directly keeps both cases covered.
    (cfg_dir / "providers.json").write_text(
        json.dumps(
            {
                "done": {"url": "http://127.0.0.1:4999", "token_path": "~/custom/done-token"},
                "calendar": {
                    "gog_bin": "~/bin/gog-custom",
                    "account": "user@example.com",
                    "default_calendar": "team",
                    "calendars": {"team": "team@example.com"},
                },
            }
        )
    )
    assert native_apps.CalendarProvider(home=cfg_home).gog_bin == gog
