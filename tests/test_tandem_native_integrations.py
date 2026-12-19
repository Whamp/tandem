"""Offline tests for Browser, Google Messages, Signal, and `tandem onboard --scan`."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from freefall.commands import Command, parse_line
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from tandem import mcp_client, native_browser, native_executor, native_signal, onboard, t3
from tandem.native_hub import NativeHub


def test_safety_gate_classifies_browser_messages_and_signal() -> None:
    gate = SafetyGate()

    allow_lines = [
        'native "browser status"',
        'native "browser tabs"',
        'native "browser open https://example.com"',
        'native "browser read B1"',
        'native "browser snapshot B1 search"',
        'native "browser close B1"',
        'native "web tabs"',
        'native "messages recent"',
        'native "messages recent 10"',
        'native "messages unread"',
        'native "messages search Alex"',
        'native "messages read M1 5"',
        'native "messages code chase"',
        'native "sms unread"',
        'native "signal status"',
        'native "signal contacts"',
        'native "signal contacts Alex"',
        'native "signal groups"',
        'native "signal recent"',
        'native "executor status"',
        'native "executor tools"',
        'native "executor search"',
        'native "executor search unraid"',
        'native "executor describe tools.unraid.get_array_status"',
        'native "exec search exa"',
    ]
    for raw in allow_lines:
        cmd = parse_line(raw)
        assert isinstance(cmd, Command), f"expected Command for {raw}"
        v = gate.rule_check(cmd)
        assert v is not None and v.action == "allow", f"expected allow for {raw}, got {v}"

    confirm_lines = [
        'native "browser click B1 e12"',
        'native "browser fill B1 e12 hello world"',
        'native "web click B1 e3"',
        'native "messages archive M1"',
        'native "messages mark-unread M1"',
        'native "messages mark-read M1"',
        'native "messages mute M1"',
        'native "messages unmute M1"',
        'native "sms archive M1"',
        'native "signal send S1 On my way"',
        'native "executor call tools.unraid.get_array_status {}"',
        'native "executor run return await tools.unraid.get_array_status({});"',
        'native "exec call tools.exa.web_search_exa {}"',
        'native "exec run return 1;"',
    ]
    for raw in confirm_lines:
        cmd = parse_line(raw)
        assert isinstance(cmd, Command), f"expected Command for {raw}"
        v = gate.rule_check(cmd)
        assert v is not None and v.action == "confirm", f"expected confirm for {raw}, got {v}"

    deny_lines = [
        'native "browser eval alert(1)"',
        'native "browser execute return 1"',
        'native "messages send M1 hi"',
        'native "messages delete M1"',
        'native "signal delete S1"',
        'native "signal link Tandem"',
        'native "executor eval 1+1"',
        'native "executor delete app"',
    ]
    for raw in deny_lines:
        cmd = parse_line(raw)
        assert isinstance(cmd, Command), f"expected Command for {raw}"
        v = gate.rule_check(cmd)
        assert v is not None and v.action == "deny", f"expected deny for {raw}, got {v}"


def test_mcp_extract_tool_result_accepts_plain_text_and_json() -> None:
    json_resp = SimpleNamespace(
        isError=False,
        structuredContent=None,
        content=[SimpleNamespace(type="text", text='{"ok": true}')],
    )
    assert mcp_client._extract_tool_result("demo", json_resp) == {"ok": True}

    plain_resp = SimpleNamespace(
        isError=False,
        structuredContent=None,
        content=[SimpleNamespace(type="text", text="tab: 12\nHello world")],
    )
    assert mcp_client._extract_tool_result("demo", plain_resp) == {"text": "tab: 12\nHello world"}


def test_browser_provider_url_validation_isolation_and_ephemeral_cleanup() -> None:
    bridge = native_browser.BrowseBridge(binary="/bin/true")
    browser = native_browser.BrowserProvider(bridge=bridge)
    stop = KillSwitch()

    tabs_mock = AsyncMock(
        side_effect=[
            {"tab": 101, "url": "https://example.com/", "title": "Example"},
            {"tab": 102, "url": "https://ephemeral.test/", "title": "Temp"},
            {"closed": True},
            {"closed": True},
        ]
    )
    exec_mock = AsyncMock(
        side_effect=[
            {
                "text": (
                    native_browser._FLOW_BEGIN
                    + json.dumps({"url": "https://example.com/", "title": "Example", "text": "Hello page"})
                    + native_browser._FLOW_END
                )
            },
            {
                "text": (
                    native_browser._FLOW_BEGIN
                    + json.dumps({"url": "https://example.com/", "title": "Example"})
                    + native_browser._FLOW_END
                )
            },
            RuntimeError("boom reading page"),
        ]
    )

    async def run() -> None:
        with patch.object(bridge, "tabs", tabs_mock), patch.object(bridge, "execute", exec_mock):
            with pytest.raises(ValueError, match="http:// or https://"):
                await browser.execute("browser open javascript:alert(1)", stop)
            with pytest.raises(ValueError, match="http:// or https://"):
                await browser.execute("browser open file:///etc/passwd", stop)

            opened = await browser.execute("browser open https://example.com", stop)
            assert opened["handle"] == "B1"
            assert tabs_mock.call_args_list[0].args[0]["group"] == native_browser.TANDEM_TAB_GROUP

            read = await browser.execute("browser read B1", stop)
            assert read["text"] == "Hello page"

            conf = browser.confirmation("browser click B1 e7")
            assert conf is not None and "Example" in conf and "e7" in conf

            clicked = await browser.execute("browser click B1 e7", stop)
            assert clicked["clicked"] == "e7"
            with pytest.raises(ValueError, match="Repeated"):
                await browser.execute("browser click B1 e7", stop)
            with pytest.raises(ValueError, match="Invalid snapshot ref"):
                await browser.execute("browser click B1 bad;ref()", stop)

            # Ephemeral read closes its temporary tab even if `execute` fails.
            with pytest.raises(RuntimeError, match="boom reading page"):
                await browser.execute("browser read https://ephemeral.test/", stop)
            assert tabs_mock.call_args_list[2].args[0] == {"action": "close", "tab": 102}

            closed = await browser.execute("browser close B1", stop)
            assert closed["closed"] == "B1"

    asyncio.run(run())


def test_messages_provider_runs_saved_flows_with_handles_and_lock(tmp_path: Path) -> None:
    flows_dir = tmp_path / "web-flows"
    msg_dir = flows_dir / "messages"
    msg_dir.mkdir(parents=True)
    (flows_dir / "_shared.js").write_text("// shared\n")
    (msg_dir / "_shared.js").write_text("// msg shared\n")
    (msg_dir / "conversations.js").write_text("return {};\n")
    (msg_dir / "read-thread.js").write_text("return {};\n")
    (msg_dir / "manage.js").write_text("return {};\n")
    state_dir = tmp_path / ".state"

    bridge = native_browser.BrowseBridge(binary="/bin/true")
    prov = native_browser.MessagesProvider(
        bridge=bridge,
        flows_dir=flows_dir,
        state_dir=state_dir,
        web_script=tmp_path / "missing-web-script",
    )
    assert prov.available() is True
    stop = KillSwitch()

    def wrap_res(obj: dict) -> dict[str, str]:
        return {"text": native_browser._FLOW_BEGIN + json.dumps(obj) + native_browser._FLOW_END}

    exec_mock = AsyncMock(
        side_effect=[
            wrap_res(
                {
                    "result": {
                        "unread": 1,
                        "conversations": [
                            {
                                "id": "c-10",
                                "name": "Alex",
                                "unread": True,
                                "when": "2 min",
                                "day": "2026-12-18",
                                "text": "Hi!",
                            }
                        ],
                    }
                }
            ),
            wrap_res(
                {
                    "result": {
                        "name": "Alex",
                        "was_unread": True,
                        "messages": [{"from": "Alex", "time": "2026-12-18 09:40", "text": "Hi!"}],
                    }
                }
            ),
            wrap_res({"result": {"ok": True}}),
            wrap_res(
                {"failure": {"error": "not signed in", "url": "https://accounts.google.com/signin", "title": "Sign in"}}
            ),
        ]
    )

    async def run() -> None:
        with patch.object(bridge, "execute", exec_mock):
            recent = await prov.execute("messages recent 5", stop)
            assert recent["count"] == 1
            assert recent["conversations"][0]["handle"] == "M1"
            assert (state_dir / "web-messages.lock").is_file()

            thread = await prov.execute("messages read M1 5", stop)
            assert thread["name"] == "Alex"
            assert thread["messages"][0]["text"] == "Hi!"

            conf = prov.confirmation("messages archive M1")
            assert conf is not None and "Alex" in conf and "Archive" in conf

            archived = await prov.execute("messages archive M1", stop)
            assert archived["action"] == "archive"
            with pytest.raises(ValueError, match="Repeated"):
                await prov.execute("messages archive M1", stop)

            with pytest.raises(RuntimeError, match="requires sign-in"):
                await prov.execute("messages recent", stop)

            with pytest.raises(ValueError, match="handle like M1"):
                await prov.execute("messages read M9", stop)

    asyncio.run(run())


def test_signal_provider_jsonrpc_over_unix_socket() -> None:
    # Keep AF_UNIX socket path short (< 108 bytes).
    with tempfile.TemporaryDirectory(prefix="tnd-sig-") as td:
        sock_path = Path(td) / "sig.sock"
        sent_calls: list[dict] = []

        async def run() -> None:
            async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    req = json.loads(line.decode("utf-8"))
                    method = req["method"]
                    req_id = req["id"]
                    if method == "version":
                        # Push one async incoming notification before the response.
                        note = {
                            "jsonrpc": "2.0",
                            "method": "receive",
                            "params": {
                                "envelope": {
                                    "sourceNumber": "+15035550100",
                                    "sourceName": "Alex",
                                    "timestamp": 1700000000000,
                                    "dataMessage": {"message": "See you at 5"},
                                }
                            },
                        }
                        writer.write((json.dumps(note) + "\n").encode("utf-8"))
                        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"version": "0.14.11"}}
                    elif method == "listContacts":
                        resp = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": [{"number": "+15035550100", "name": "Alex"}],
                        }
                    elif method == "listGroups":
                        resp = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": [{"id": "grp-abc", "name": "Family", "members": ["a", "b"]}],
                        }
                    elif method == "send":
                        sent_calls.append(req["params"])
                        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"timestamp": 1700000000123}}
                    else:
                        resp = {"jsonrpc": "2.0", "id": req_id, "error": {"message": "unknown"}}
                    writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                    await writer.drain()
                writer.close()
                await writer.wait_closed()

            server = await asyncio.start_unix_server(handle_client, path=str(sock_path))
            prov = native_signal.SignalProvider(socket_path=sock_path, account="+15035550199")
            stop = KillSwitch()
            try:
                assert prov.available() is True
                st = await prov.execute("signal status", stop)
                assert st["transport"] == "socket"
                assert st["version"]["version"] == "0.14.11"

                recent = await prov.execute("signal recent", stop)
                assert recent["count"] == 1
                assert recent["messages"][0]["text"] == "See you at 5"
                assert recent["messages"][0]["handle"] == "S1"

                contacts = await prov.execute("signal contacts alex", stop)
                assert contacts["contacts"] == [{"handle": "S1", "name": "Alex"}]

                groups = await prov.execute("signal groups", stop)
                assert groups["groups"][0]["handle"] == "G1"

                conf = prov.confirmation("signal send G1 Running 5 min late")
                assert conf is not None and "Family" in conf and "Running 5 min late" in conf

                sent = await prov.execute("signal send G1 Running 5 min late", stop)
                assert sent["sent"] is True
                assert sent_calls[0]["groupId"] == "grp-abc"
                with pytest.raises(ValueError, match="Repeated"):
                    await prov.execute("signal send G1 Running 5 min late", stop)
            finally:
                await prov.close()
                server.close()
                await server.wait_closed()

        asyncio.run(run())


def test_onboard_scan_sanitizes_secrets_classifies_apps_and_writes_fail_closed_manifest(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".pi/agent").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    (home / ".t3/userdata").mkdir(parents=True)
    apps_dir = home / ".local/share/applications"
    apps_dir.mkdir(parents=True)
    flows_dir = home / ".config/tandem/web-flows/whatsapp"
    flows_dir.mkdir(parents=True)
    (flows_dir / "conversations.js").write_text("// list whatsapp\n")

    # MCP configs containing secrets in env/headers/query that must NEVER appear in scan output.
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "exa": {
                        "url": "https://mcp.exa.ai/mcp?api_key=SUPER_SECRET_KEY",
                        "headers": {"Authorization": "Bearer TOP_SECRET"},
                    },
                    "msgvault": {
                        "command": "/usr/local/bin/msgvault",
                        "args": ["mcp", "--token=INLINE_SECRET"],
                        "env": {"SECRET_ENV": "DO_NOT_LEAK"},
                    },
                }
            }
        )
    )
    (home / ".codex/config.toml").write_text(
        '[mcp_servers.arr]\ncommand = "/usr/bin/arr-mcp"\nargs = ["serve"]\n'
        '[mcp_servers.disabled_srv]\nurl = "https://disabled.example/mcp"\nenabled = false\n'
    )
    (home / ".t3/userdata/server-runtime.json").write_text(json.dumps({"origin": "http://127.0.0.1:3773"}))

    # Desktop entries: Omarchy webapps (with %u and port), hidden entry, and native app.
    (apps_dir / "WhatsApp.desktop").write_text(
        "[Desktop Entry]\nName=WhatsApp\nExec=omarchy-launch-webapp https://web.whatsapp.com\n"
    )
    (apps_dir / "HomeNVR.desktop").write_text(
        "[Desktop Entry]\nName=HomeNVR\nExec=omarchy-launch-webapp http://192.0.2.10:5000/\n"
    )
    (apps_dir / "GoogleMessages.desktop").write_text(
        "[Desktop Entry]\nName=Google Messages\nExec=omarchy-launch-webapp https://messages.google.com/web\n"
    )
    (apps_dir / "Hidden.desktop").write_text("[Desktop Entry]\nName=Hidden\nHidden=true\nExec=true\n")
    (apps_dir / "Signal.desktop").write_text("[Desktop Entry]\nName=Signal\nExec=signal-desktop -- %u\n")

    t3_c = t3.T3Code()
    t3_c.binary = None
    t3_c.bridge = None
    t3_c.http_url = None
    hub = NativeHub(t3_client=t3_c, providers=[])

    async def run() -> None:
        report = await onboard.run_scan(home=home, hub=hub, app_dirs=[apps_dir], busctl_bin="")
        serialized = json.dumps(report.to_dict())
        assert "SUPER_SECRET_KEY" not in serialized
        assert "TOP_SECRET" not in serialized
        assert "INLINE_SECRET" not in serialized
        assert "DO_NOT_LEAK" not in serialized

        # Exa URL is sanitized to scheme+host+path.
        exa = next(m for m in report.mcp_servers if m.name == "exa")
        assert exa.target == "https://mcp.exa.ai/mcp"

        # Webapps split cleanly; WhatsApp with saved flow sorts before HomeNVR; HomeNVR keeps port/scheme.
        webapp_actions = [a for a in report.plan if a.tier == "webapp_browse"]
        assert [a.app for a in webapp_actions] == ["WhatsApp", "HomeNVR"]
        assert "Saved `browse` flow" in webapp_actions[0].next_step
        assert "http://192.0.2.10:5000" in webapp_actions[1].summary
        # Google Messages is covered by built-in `messages` so not listed as uncovered webapp.
        assert all(a.app != "Google Messages" for a in webapp_actions)

        # Fail-closed starter manifest disables all candidates until user approves.
        manifest = onboard.render_manifest_draft(report)
        assert "exa" in manifest["mcp_candidates"]
        assert "arr" in manifest["mcp_candidates"]
        assert "disabled_srv" not in manifest["mcp_candidates"]
        assert "msgvault" not in manifest["mcp_candidates"]
        assert manifest["mcp_candidates"]["exa"]["enabled"] is False
        assert manifest["mcp_candidates"]["exa"]["read_tools"] == []
        assert manifest["mcp_candidates"]["exa"]["confirm_tools"] == []

        text = onboard.format_report(report)
        assert "Tandem Onboarding Scan" in text
        await hub.close()

    asyncio.run(run())


def test_onboard_scan_respects_providers_json_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TANDEM_PROVIDERS_CONFIG", raising=False)
    home = tmp_path / "home"
    cfg_dir = home / ".config/tandem"
    cfg_dir.mkdir(parents=True)
    apps_dir = home / ".local/share/applications"
    apps_dir.mkdir(parents=True)
    custom_flows = home / "custom-flows/whatsapp"
    custom_flows.mkdir(parents=True)
    (custom_flows / "conversations.js").write_text("// list\n")
    done_tok = home / "secrets/done-token"
    done_tok.parent.mkdir(parents=True)
    done_tok.write_text("tok")
    path_bin = tmp_path / "path-bin"
    path_bin.mkdir()
    gog_on_path = path_bin / "gog"
    gog_on_path.write_text("#!/bin/sh\n")
    gog_on_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(path_bin))
    (cfg_dir / "providers.json").write_text(
        json.dumps(
            {
                "done": {"token_path": "~/secrets/done-token", "webapp_host": "tasks.example.com"},
                "calendar": {"gog_bin": "gog"},
                "messages": {"flows_dir": "~/custom-flows"},
            }
        )
    )
    (apps_dir / "Tasks.desktop").write_text(
        "[Desktop Entry]\nName=Tasks\nExec=omarchy-launch-webapp https://tasks.example.com/\n"
    )
    t3_c = t3.T3Code()
    t3_c.binary = None
    t3_c.bridge = None
    t3_c.http_url = None
    hub = NativeHub(t3_client=t3_c, providers=[])

    async def run() -> None:
        report = await onboard.run_scan(home=home, hub=hub, app_dirs=[apps_dir], busctl_bin="")
        assert report.local_tools["done-token"] == str(done_tok)
        assert report.local_tools["gog-workspace"] == str(gog_on_path)
        assert "whatsapp" in report.saved_web_flows
        tasks_app = next(a for a in report.desktop_apps if a.name == "Tasks")
        assert tasks_app.covered_by == "done"
        await hub.close()

    asyncio.run(run())


def test_executor_provider_discovery_reads_confirmations_and_dedup(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".pi/agent").mkdir(parents=True)
    (home / ".pi/agent/mcp.json").write_text(
        json.dumps({"mcpServers": {"executor": {"url": "https://executor.example.ts.net/mcp/"}}})
    )
    assert native_executor.discover_executor_url(home=home) == "https://executor.example.ts.net/mcp"
    (home / ".pi/agent/mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "executor": {
                        "command": "executor",
                        "args": ["mcp", "--host", "https://executor.example.ts.net"],
                    }
                }
            }
        )
    )
    assert native_executor.discover_executor_url(home=home) == "https://executor.example.ts.net/mcp"

    tok = tmp_path / "executor-oauth.json"
    prov = native_executor.ExecutorProvider(url="https://executor.example.ts.net/mcp", token_path=tok)
    assert prov.available() is False
    tok.write_text(json.dumps({"tokens": {"access_token": "tok-1", "token_type": "Bearer"}}))
    assert prov.available() is True

    fake_mcp = AsyncMock()
    fake_mcp.list_tools.return_value = ["search", "describe", "call", "execute"]
    fake_mcp.call_tool.side_effect = [
        {"items": [{"path": "tools.unraid.get_array_status", "description": "Array status"}], "namespaces": []},
        {"items": [{"path": "tools.unraid.get_array_status", "schema": {}}]},
        {"status": "completed", "execution": {"ok": True, "value": {"state": "STARTED"}}},
        {"status": "completed", "execution": {"ok": True, "value": {"state": "STARTED"}}},
    ]
    prov._mcp = fake_mcp
    stop = KillSwitch()

    async def run() -> None:
        st = await prov.execute("executor status", stop)
        assert st["connected"] is True and st["tools"] == ["search", "describe", "call", "execute"]

        found = await prov.execute("executor search unraid", stop)
        assert found["query"] == "unraid"
        assert found["items"] == [{"path": "tools.unraid.get_array_status", "description": "Array status"}]
        fake_mcp.call_tool.assert_any_call("search", {"limit": 10, "query": "unraid"})

        desc = await prov.execute("executor describe tools.unraid.get_array_status", stop)
        assert desc["paths"] == ["tools.unraid.get_array_status"]
        fake_mcp.call_tool.assert_any_call("describe", {"paths": ["tools.unraid.get_array_status"]})

        call_conf = prov.confirmation("executor call tools.unraid.get_array_status {}")
        assert call_conf is not None and "get_array_status" in call_conf
        called = await prov.execute("executor call tools.unraid.get_array_status {}", stop)
        assert called["called"] == "tools.unraid.get_array_status"
        with pytest.raises(ValueError, match="Repeated"):
            await prov.execute("executor call tools.unraid.get_array_status {}", stop)

        code = "return await tools.unraid.get_array_status({});"
        conf = prov.confirmation(f"executor run {code}")
        assert conf is not None and "get_array_status" in conf

        ran = await prov.execute(f"executor run {code}", stop)
        assert ran["executed"] is True
        with pytest.raises(ValueError, match="Repeated"):
            await prov.execute(f"executor run {code}", stop)

        with pytest.raises(ValueError, match="tool paths"):
            await prov.execute("executor describe", stop)

    asyncio.run(run())


def test_refreshing_oauth_provider_refreshes_before_interactive_login(tmp_path: Path) -> None:
    from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken
    from pydantic import AnyUrl

    tok_path = tmp_path / "oauth.json"
    storage = mcp_client.FileTokenStorage(tok_path)

    async def run() -> None:
        await storage.set_client_info(
            OAuthClientInformationFull(
                client_id="cid-1",
                redirect_uris=[AnyUrl("http://127.0.0.1/callback")],
                token_endpoint_auth_method="none",
            )
        )
        await storage.set_tokens(OAuthToken(access_token="expired", token_type="Bearer", refresh_token="ref-1"))
        # Preserves prior refresh_token if a refresh response omits it.
        await storage.set_tokens(OAuthToken(access_token="new-tok", token_type="Bearer"))
        stored = await storage.get_tokens()
        assert stored is not None and stored.access_token == "new-tok" and stored.refresh_token == "ref-1"

        provider = mcp_client._RefreshingOAuthClientProvider(
            server_url="https://executor.example/mcp",
            client_metadata=OAuthClientMetadata(
                client_name="Tandem",
                redirect_uris=[AnyUrl("http://127.0.0.1/callback")],
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                token_endpoint_auth_method="none",
            ),
            storage=storage,
            redirect_handler=AsyncMock(side_effect=RuntimeError("should not prompt")),
            callback_handler=AsyncMock(side_effect=RuntimeError("should not callback")),
        )
        await provider._initialize()
        provider.context.oauth_metadata = OAuthMetadata(
            issuer=AnyUrl("https://executor.example/api/auth"),
            authorization_endpoint=AnyUrl("https://executor.example/api/auth/oauth2/authorize"),
            token_endpoint=AnyUrl("https://executor.example/api/auth/oauth2/token"),
        )
        req = await provider._perform_authorization()
        assert str(req.url) == "https://executor.example/api/auth/oauth2/token"
        assert b"grant_type=refresh_token" in req.content
        assert b"refresh_token=ref-1" in req.content

    asyncio.run(run())
