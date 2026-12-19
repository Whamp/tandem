"""Passive 4-layer desktop onboarding scanner for Tandem (`tandem onboard --scan`).

Inspects local agent MCP configs, Linux OS buses (MPRIS/Hyprland/cua-driver),
installed `.desktop` files (separating Omarchy/Chromium webapps from native apps),
and local CLIs/web-flows without sending network traffic, opening windows, or
reading/printing secrets (env vars, headers, tokens, and URL query strings are
stripped).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import shutil
import sys
import tomllib
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tandem.native_apps import _expand_path, _resolve_executable, load_provider_config
from tandem.native_hub import NativeHub
from tandem.native_signal import discover_signal_accounts, discover_signal_socket

DEFAULT_MANIFEST_PATH = Path.home() / ".config/tandem/native-apps.json"

# Webapp hosts already handled by a faster built-in Tandem native provider.
_WEBAPP_BUILTIN_MAP: dict[str, str] = {
    "calendar.google.com": "calendar",
    "mail.google.com": "email",
    "mail.proton.me": "email",
    "messages.google.com": "messages",
    "open.spotify.com": "spotify",
}

# Webapp hosts matching a saved site folder in ~/.config/tandem/web-flows/.
_WEBAPP_FLOW_HINTS: dict[str, str] = {
    "web.whatsapp.com": "whatsapp",
    "messages.google.com": "messages",
    "mail.google.com": "gmail",
}

# Existing MCP server names already wired directly into Tandem's built-in NativeHub.
_MCP_BUILTIN_MAP: dict[str, str] = {
    "t3": "t3",
    "t3-code": "t3",
    "msgvault": "email",
    "browse": "browser",
    "executor": "executor",
}


@dataclass(frozen=True)
class DiscoveredMcp:
    name: str
    transport: str
    target: str
    sources: list[str]
    enabled: bool = True
    builtin_provider: str | None = None


@dataclass(frozen=True)
class DiscoveredDesktopApp:
    name: str
    desktop_file: str
    kind: str  # "webapp" | "native"
    exec_cmd: str
    url_host: str | None = None
    url_origin: str | None = None
    wm_class: str | None = None
    covered_by: str | None = None
    saved_flow_site: str | None = None


@dataclass(frozen=True)
class OnboardingAction:
    tier: str  # "connected" | "needs_setup" | "mcp_candidate" | "webapp_browse" | "native_rea_or_ui"
    app: str
    summary: str
    next_step: str


@dataclass
class ScanReport:
    connected_providers: list[dict[str, Any]] = field(default_factory=list)
    unavailable_providers: list[dict[str, Any]] = field(default_factory=list)
    prompt_chars: int = 0
    mcp_servers: list[DiscoveredMcp] = field(default_factory=list)
    os_buses: dict[str, Any] = field(default_factory=dict)
    desktop_apps: list[DiscoveredDesktopApp] = field(default_factory=list)
    local_tools: dict[str, str | None] = field(default_factory=dict)
    saved_web_flows: list[str] = field(default_factory=list)
    plan: list[OnboardingAction] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sanitize_url(raw: str) -> str:
    """Keep scheme + host + path; drop credentials, query parameters, and fragments."""
    parts = urllib.parse.urlsplit(raw.strip())
    if not parts.scheme or not parts.hostname:
        return raw.strip().split("?", 1)[0]
    netloc = parts.hostname
    if parts.port is not None:
        netloc = f"{netloc}:{parts.port}"
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _sanitize_command(cmd: str, args: list[Any] | None) -> str:
    """Keep binary basename and flag/subcommand shape without secret-like values."""
    base = Path(cmd).name if cmd else ""
    safe_args: list[str] = []
    for item in (args or [])[:4]:
        tok = str(item)
        if "=" in tok and any(k in tok.lower() for k in ("key", "token", "secret", "pass", "auth")):
            key, _, _ = tok.partition("=")
            safe_args.append(f"{key}=<redacted>")
        elif tok.startswith(("http://", "https://")):
            safe_args.append(_sanitize_url(tok))
        else:
            safe_args.append(tok)
    return " ".join([base, *safe_args]).strip()


def scan_mcp_configs(home: Path | None = None) -> list[DiscoveredMcp]:
    """Layer 1: scan existing agent MCP configs and local T3 runtime metadata."""
    root = home or Path.home()
    merged: dict[str, dict[str, Any]] = {}

    def record(name: str, transport: str, target: str, source: str, enabled: bool = True) -> None:
        key = name.strip()
        if not key:
            return
        cur = merged.get(key)
        if cur is None:
            merged[key] = {
                "name": key,
                "transport": transport,
                "target": target,
                "sources": [source],
                "enabled": enabled,
                "builtin_provider": _MCP_BUILTIN_MAP.get(key.lower()),
            }
        else:
            if source not in cur["sources"]:
                cur["sources"].append(source)
            cur["enabled"] = cur["enabled"] or enabled

    json_configs: list[tuple[str, Path]] = [
        ("claude", root / ".claude.json"),
        ("pi", root / ".pi/agent/mcp.json"),
        ("antigravity", root / ".gemini/config/mcp_config.json"),
    ]
    for source, path in json_configs:
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        servers = doc.get("mcpServers") or doc.get("servers") or {}
        if not isinstance(servers, dict):
            continue
        for name, cfg in servers.items():
            if not isinstance(cfg, dict):
                continue
            enabled = cfg.get("enabled", True) is not False
            url = cfg.get("url") or cfg.get("serverUrl")
            cmd = cfg.get("command")
            if isinstance(url, str) and url:
                record(name, "http", _sanitize_url(url), source, enabled)
            elif isinstance(cmd, str) and cmd:
                args = cfg.get("args") if isinstance(cfg.get("args"), list) else []
                record(name, "stdio", _sanitize_command(cmd, args), source, enabled)

    codex_cfg = root / ".codex/config.toml"
    if codex_cfg.is_file():
        try:
            doc = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}
        servers = doc.get("mcp_servers") or {}
        if isinstance(servers, dict):
            for name, cfg in servers.items():
                if not isinstance(cfg, dict):
                    continue
                enabled = cfg.get("enabled", True) is not False
                url = cfg.get("url")
                cmd = cfg.get("command")
                if isinstance(url, str) and url:
                    record(name, "http", _sanitize_url(url), "codex", enabled)
                elif isinstance(cmd, str) and cmd:
                    args = cfg.get("args") if isinstance(cfg.get("args"), list) else []
                    record(name, "stdio", _sanitize_command(cmd, args), "codex", enabled)

    t3_runtime = root / ".t3/userdata/server-runtime.json"
    if t3_runtime.is_file():
        try:
            rt = json.loads(t3_runtime.read_text(encoding="utf-8"))
            origin = rt.get("origin")
            if isinstance(origin, str) and origin:
                record("t3-code", "http", _sanitize_url(origin.rstrip("/") + "/mcp"), "t3-runtime", True)
        except (OSError, ValueError):
            pass

    return [DiscoveredMcp(**entry) for _, entry in sorted(merged.items())]


async def scan_os_buses(*, busctl_bin: str | None = None) -> dict[str, Any]:
    """Layer 2: inspect local Linux OS buses and WM sockets (read-only)."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    hypr_sock = Path(xdg) / "hypr" / sig / ".socket.sock" if (sig and xdg) else None
    mpris_players: list[str] = []
    notifications = False
    busctl = busctl_bin if busctl_bin is not None else shutil.which("busctl")
    if busctl:
        try:
            proc = await asyncio.create_subprocess_exec(
                busctl,
                "--user",
                "list",
                "--no-legend",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
            if proc.returncode == 0:
                for line in out_b.decode("utf-8", "replace").splitlines():
                    if not line:
                        continue
                    svc = line.split()[0]
                    if svc.startswith("org.mpris.MediaPlayer2."):
                        mpris_players.append(svc.removeprefix("org.mpris.MediaPlayer2."))
                    elif svc == "org.freedesktop.Notifications":
                        notifications = True
        except (OSError, TimeoutError):
            pass
    sig_sock = discover_signal_socket()
    return {
        "hyprland_socket": bool(hypr_sock and hypr_sock.is_socket()),
        "mpris_players": sorted(mpris_players),
        "notifications_bus": notifications,
        "signal_socket": str(sig_sock) if sig_sock else None,
        "cua_driver": bool(shutil.which("cua-driver")),
    }


def _parse_desktop_entry(path: Path) -> dict[str, str] | None:
    """Parse the `[Desktop Entry]` section without ConfigParser `%` interpolation errors."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    in_entry = False
    fields: dict[str, str] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_entry = line == "[Desktop Entry]"
            continue
        if not in_entry or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key not in fields:
            fields[key.strip()] = value.strip()
    if fields.get("Hidden", "").lower() == "true" or fields.get("NoDisplay", "").lower() == "true":
        return None
    if not fields.get("Name") or not fields.get("Exec"):
        return None
    return fields


def _extract_webapp_target(exec_cmd: str) -> tuple[str, str] | None:
    """Return `(hostname, origin)` when `Exec=` launches an Omarchy or Chromium webapp."""
    try:
        tokens = shlex.split(exec_cmd)
    except ValueError:
        tokens = exec_cmd.split()
    if not tokens:
        return None
    raw_url: str | None = None
    first = Path(tokens[0]).name
    if first == "omarchy-launch-webapp":
        for tok in tokens[1:]:
            if tok.startswith(("http://", "https://")):
                raw_url = tok
                break
    if raw_url is None:
        for tok in tokens[1:]:
            if tok.startswith("--app="):
                candidate = tok.removeprefix("--app=")
                if candidate.startswith(("http://", "https://")):
                    raw_url = candidate
                    break
    if raw_url is None:
        return None
    parts = urllib.parse.urlsplit(raw_url)
    if not parts.hostname:
        return None
    netloc = parts.hostname if parts.port is None else f"{parts.hostname}:{parts.port}"
    return parts.hostname, f"{parts.scheme}://{netloc}"


def _builtin_webapp_map(home: Path | None = None) -> dict[str, str]:
    mapping = dict(_WEBAPP_BUILTIN_MAP)
    cfg = load_provider_config(home=home)
    done_cfg = cfg.get("done")
    if isinstance(done_cfg, dict) and isinstance(done_cfg.get("webapp_host"), str) and done_cfg["webapp_host"].strip():
        mapping[done_cfg["webapp_host"].strip().lower()] = "done"
    extra = cfg.get("webapp_builtin_map")
    if isinstance(extra, dict):
        for host, provider in extra.items():
            if isinstance(host, str) and isinstance(provider, str) and host.strip() and provider.strip():
                mapping[host.strip().lower()] = provider.strip()
    return mapping


def scan_desktop_apps(
    *,
    app_dirs: list[Path] | None = None,
    saved_flows: set[str] | None = None,
    home: Path | None = None,
) -> list[DiscoveredDesktopApp]:
    """Layer 3: inspect `.desktop` launchers to split Chromium webapps from native apps."""
    dirs = app_dirs if app_dirs is not None else [Path.home() / ".local/share/applications"]
    flows = saved_flows or set()
    builtin_map = _builtin_webapp_map(home=home)
    seen_names: set[str] = set()
    apps: list[DiscoveredDesktopApp] = []

    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.desktop")):
            fields = _parse_desktop_entry(path)
            if fields is None:
                continue
            name = fields["Name"]
            if name in seen_names:
                continue
            seen_names.add(name)
            exec_cmd = fields["Exec"]
            target = _extract_webapp_target(exec_cmd)
            wm_class = fields.get("StartupWMClass")
            if target:
                host, origin = target
                covered = builtin_map.get(host.lower())
                flow_site = _WEBAPP_FLOW_HINTS.get(host.lower())
                if flow_site and flow_site not in flows:
                    flow_site = None
                apps.append(
                    DiscoveredDesktopApp(
                        name=name,
                        desktop_file=path.name,
                        kind="webapp",
                        exec_cmd=exec_cmd.split()[0],
                        url_host=host,
                        url_origin=origin,
                        wm_class=wm_class,
                        covered_by=covered,
                        saved_flow_site=flow_site,
                    )
                )
            else:
                low_exec = exec_cmd.lower()
                covered = None
                if "t3code" in low_exec or "t3-code" in low_exec:
                    covered = "t3"
                elif "spotify" in low_exec:
                    covered = "spotify"
                apps.append(
                    DiscoveredDesktopApp(
                        name=name,
                        desktop_file=path.name,
                        kind="native",
                        exec_cmd=Path(exec_cmd.split()[0].strip('"')).name,
                        wm_class=wm_class,
                        covered_by=covered,
                    )
                )
    return apps


def scan_local_tools(home: Path | None = None) -> tuple[dict[str, str | None], list[str]]:
    """Layer 4: inspect local CLIs, local APIs, and saved `browse` web-flow sites."""
    root = home or Path.home()
    cfg = load_provider_config(home=root)
    cal_cfg = cfg.get("calendar") if isinstance(cfg.get("calendar"), dict) else {}
    done_cfg = cfg.get("done") if isinstance(cfg.get("done"), dict) else {}
    msg_cfg = cfg.get("messages") if isinstance(cfg.get("messages"), dict) else {}

    gog_candidate = _resolve_executable(cal_cfg["gog_bin"], home=root) if cal_cfg.get("gog_bin") else None
    gog_path = str(gog_candidate) if (gog_candidate and gog_candidate.is_file()) else shutil.which("gog")

    done_token_candidate = (
        _expand_path(done_cfg["token_path"], home=root)
        if done_cfg.get("token_path")
        else (root / ".config/tandem/done-token")
    )

    probes: dict[str, str | None] = {
        "browse": shutil.which("browse")
        or (str(root / ".local/bin/browse") if (root / ".local/bin/browse").is_file() else None),
        "msgvault": shutil.which("msgvault"),
        "gog-workspace": gog_path,
        "done-token": str(done_token_candidate) if done_token_candidate.is_file() else None,
        "signal-cli": shutil.which("signal-cli"),
        "signal-desktop": shutil.which("signal-desktop"),
        "spotify": shutil.which("spotify"),
        "gh": shutil.which("gh"),
        "rea": shutil.which("rea"),
    }
    flows_dir = (
        _expand_path(msg_cfg["flows_dir"], home=root)
        if msg_cfg.get("flows_dir")
        else (root / ".config/tandem/web-flows")
    )
    flow_sites: list[str] = []
    if flows_dir.is_dir():
        for site_dir in sorted(flows_dir.iterdir()):
            if site_dir.is_dir() and any(p.name != "_shared.js" for p in site_dir.glob("*.js")):
                flow_sites.append(site_dir.name)
    return probes, flow_sites


def build_plan(
    *,
    hub: NativeHub,
    mcp_servers: list[DiscoveredMcp],
    desktop_apps: list[DiscoveredDesktopApp],
    local_tools: dict[str, str | None],
    signal_accounts: list[str],
) -> list[OnboardingAction]:
    """Synthesize a ranked onboarding plan from the 4 discovery layers."""
    plan: list[OnboardingAction] = []
    connected_names = {p.name for p in hub.available_providers()}

    for provider in hub.available_providers():
        plan.append(
            OnboardingAction(
                tier="connected",
                app=provider.name,
                summary=provider.summary,
                next_step=f'Ready via `native "help {provider.name}"`',
            )
        )

    # Flag known built-in providers that only need one-time user setup (e.g., Signal or T3 OAuth).
    if "signal" not in connected_names and (local_tools.get("signal-desktop") or local_tools.get("signal-cli")):
        if not local_tools.get("signal-cli"):
            step = "Install `signal-cli` (`brew install signal-cli`) then link once (`signal-cli link -n Tandem`)."
        elif not signal_accounts:
            step = "Link companion device once: `signal-cli link -n Tandem` (scan QR in Signal on phone)."
        else:
            step = "Start `signal-cli` or check `python -m tandem.native_signal`."
        plan.append(
            OnboardingAction(
                tier="needs_setup",
                app="signal",
                summary="Signal Desktop is installed (hardened Electron + SQLCipher); companion JSON-RPC needed",
                next_step=step,
            )
        )

    if "t3" not in connected_names and any(m.name == "t3-code" for m in mcp_servers):
        plan.append(
            OnboardingAction(
                tier="needs_setup",
                app="t3",
                summary="T3 Code local MCP server detected",
                next_step="Run `python -m tandem.t3 auth` to complete one-time OAuth consent.",
            )
        )

    if "executor" not in connected_names and any(m.name == "executor" for m in mcp_servers):
        plan.append(
            OnboardingAction(
                tier="needs_setup",
                app="executor",
                summary="Executor V2 MCP hub detected (aggregates local/cloud MCP servers behind one OAuth login)",
                next_step="Run `python -m tandem.native_executor auth` to complete one-time OAuth consent.",
            )
        )

    # Candidate MCP servers already configured in other agent runtimes.
    for server in mcp_servers:
        if server.builtin_provider or not server.enabled:
            continue
        plan.append(
            OnboardingAction(
                tier="mcp_candidate",
                app=server.name,
                summary=f"Existing {server.transport} MCP ({server.target}) from {', '.join(server.sources)}",
                next_step="Review read/write tools and approve in ~/.config/tandem/native-apps.json (writes default to confirm).",
            )
        )

    # Chromium/Omarchy webapps not yet covered by a direct API provider (prioritize saved flows).
    webapps = [a for a in desktop_apps if a.kind == "webapp" and not a.covered_by]
    webapps.sort(key=lambda a: (0 if a.saved_flow_site else 1, a.name.casefold()))
    for app in webapps:
        origin = app.url_origin or f"https://{app.url_host}"
        if app.saved_flow_site:
            step = (
                f"Saved `browse` flow already exists (`web-flows/{app.saved_flow_site}`); wire like MessagesProvider."
            )
        else:
            step = f'Drivable in background tabs via `native "browser open {origin}"` or a saved `browse` flow.'
        plan.append(
            OnboardingAction(
                tier="webapp_browse",
                app=app.name,
                summary=f"Omarchy/Chromium webapp ({origin})",
                next_step=step,
            )
        )

    # Native desktop apps without a built-in provider (skip Signal if already listed in needs_setup).
    for app in desktop_apps:
        if app.kind != "native" or app.covered_by:
            continue
        if "signal" in app.exec_cmd.lower():
            continue
        plan.append(
            OnboardingAction(
                tier="native_rea_or_ui",
                app=app.name,
                summary=f"Native desktop app ({app.exec_cmd})",
                next_step="Use visual UI driving, or inspect local IPC/storage with `rea` if high-frequency.",
            )
        )

    return plan


async def run_scan(
    *,
    home: Path | None = None,
    hub: NativeHub | None = None,
    app_dirs: list[Path] | None = None,
    busctl_bin: str | None = None,
) -> ScanReport:
    """Run the read-only 4-layer onboarding scan and return a structured `ScanReport`."""
    owns_hub = hub is None
    active_hub = hub or NativeHub()
    try:
        mcp_servers = scan_mcp_configs(home=home)
        os_buses = await scan_os_buses(busctl_bin=busctl_bin)
        local_tools, saved_flows = scan_local_tools(home=home)
        desktop_apps = scan_desktop_apps(app_dirs=app_dirs, saved_flows=set(saved_flows), home=home)
        signal_accounts = discover_signal_accounts((home / ".local/share/signal-cli") if home is not None else None)
        connected = [
            {"name": p.name, "aliases": list(p.aliases), "summary": p.summary}
            for p in active_hub._providers
            if p.available()
        ]
        unavailable = [
            {"name": p.name, "aliases": list(p.aliases), "summary": p.summary}
            for p in active_hub._providers
            if not p.available()
        ]
        plan = build_plan(
            hub=active_hub,
            mcp_servers=mcp_servers,
            desktop_apps=desktop_apps,
            local_tools=local_tools,
            signal_accounts=signal_accounts,
        )
        return ScanReport(
            connected_providers=connected,
            unavailable_providers=unavailable,
            prompt_chars=len(active_hub.planner_hint()),
            mcp_servers=mcp_servers,
            os_buses=os_buses,
            desktop_apps=desktop_apps,
            local_tools=local_tools,
            saved_web_flows=saved_flows,
            plan=plan,
        )
    finally:
        if owns_hub:
            await active_hub.close()


def render_manifest_draft(report: ScanReport) -> dict[str, Any]:
    """Generate a fail-closed starter manifest (`enabled: false` until user approves)."""
    entries: dict[str, dict[str, Any]] = {}
    for server in report.mcp_servers:
        if server.builtin_provider or not server.enabled:
            continue
        entries[server.name] = {
            "enabled": False,
            "transport": server.transport,
            "target": server.target,
            "sources": server.sources,
            "read_tools": [],
            "confirm_tools": [],
            "note": "Review tool list, populate read_tools/confirm_tools, then set enabled=true.",
        }
    return {
        "schema_version": 1,
        "policy": "fail-closed (unlisted tools denied; confirm_tools always prompt)",
        "mcp_candidates": entries,
    }


def format_report(report: ScanReport) -> str:
    """Format a concise, human-readable onboarding scan summary."""
    lines: list[str] = []
    lines.append(
        f"Tandem Onboarding Scan — {len(report.connected_providers)} connected apps "
        f"({report.prompt_chars} static prompt chars, zero raw MCP schemas)"
    )
    lines.append("")

    def section(title: str, tier: str, limit: int = 20) -> None:
        items = [a for a in report.plan if a.tier == tier]
        if not items:
            return
        lines.append(f"{title} ({len(items)}):")
        for item in items[:limit]:
            lines.append(f"  - {item.app}: {item.summary}")
            lines.append(f"      -> {item.next_step}")
        if len(items) > limit:
            lines.append(f"  ... and {len(items) - limit} more (use --json for full list)")
        lines.append("")

    section("1. Connected now", "connected")
    section("2. Needs one-time setup", "needs_setup")
    section("3. Ready from existing agent MCP configs", "mcp_candidate", limit=15)
    section("4. Omarchy / Chromium webapps (eligible for browse)", "webapp_browse", limit=15)
    section("5. Other native desktop apps (UI fallback or selective rea)", "native_rea_or_ui", limit=10)

    buses = report.os_buses
    lines.append(
        "OS & local signals: "
        f"Hyprland socket={'yes' if buses.get('hyprland_socket') else 'no'}, "
        f"MPRIS players={len(buses.get('mpris_players') or [])}, "
        f"saved browse flows={len(report.saved_web_flows)} ({', '.join(report.saved_web_flows[:8])})"
    )
    return "\n".join(lines).rstrip()


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="tandem onboard", description="Discover local apps and MCP servers for Tandem."
    )
    parser.add_argument("--scan", action="store_true", help="Run the read-only 4-layer desktop discovery scan.")
    parser.add_argument("--json", action="store_true", help="Print the full scan report as JSON.")
    parser.add_argument(
        "--write-manifest",
        nargs="?",
        const=str(DEFAULT_MANIFEST_PATH),
        default=None,
        help="Write a fail-closed starter manifest draft (default: ~/.config/tandem/native-apps.json).",
    )
    args = parser.parse_args(argv)
    if not args.scan and not args.write_manifest:
        args.scan = True

    report = await run_scan()
    if args.write_manifest:
        dest = Path(args.write_manifest).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(render_manifest_draft(report), indent=2) + "\n", encoding="utf-8")
        if not args.json:
            print(f"Wrote fail-closed manifest draft to {dest}")
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
