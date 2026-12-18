# Automated App Onboarding Notes for Tandem

Notes captured while onboarding T3 Code, Done, Google Calendar, Email (`msgvault`), Spotify/MPRIS, Chromium Browser (`browse`), Google Messages, and Signal on Omarchy, aimed at generalizing app onboarding for any user's desktop.

## 1. Core Architectural Principle: Progressive Disclosure Over Schema Dumping

Connecting 5–20 desktop apps via MCP exposes hundreds of raw JSON tool schemas (68 for T3 Code and 42 for `msgvault` alone). Dumping raw schemas into the planner's system prompt bloats context, slows TTFT, and hurts model accuracy.

Instead, `NativeHub` ([native_hub.py](native_hub.py)) separates **transport** from **prompt surface**:

- **Static prompt surface (~150 tokens total):** Only a 1-line-per-app catalog (`- <app>: <1-line summary>`) plus `native "help <app>"`. Adding 20 more apps adds ~20 short lines, not 20,000 tokens of JSON schemas.
- **On-demand command card:** Calling `native "help <app>"` loads a 5–8 line human-readable command card for just that one app.
- **Host-bound opaque handles (`T1`, `D1`, `E1`):** Listing/searching returns short handles mapped in host memory to real IDs. The planner never handles raw UUIDs, URLs, or shell arguments.
- **Fail-closed safety tiers:** Every native verb is classified in `Freefall`'s `SafetyGate` into:
  1. `allow` — read-only queries, `help`, and purely local non-destructive playback controls (`spotify pause/next`).
  2. `confirm` — state-changing or outbound actions (`t3 send/start`, `done add/comment/complete`, `calendar add`), with a provider-generated human confirmation summary.
  3. `deny` — everything else by default.

## 2. Automated Discovery Pipeline (How Onboarding Should Work for Any User)

A future `tandem onboard` wizard can discover 80%+ of a user's apps automatically in under 2 seconds by scanning four local signal layers in order of reliability:

| Layer | What to scan | What it finds automatically | Example |
| --- | --- | --- | --- |
| **1. Existing MCP configs & local runtimes** | `~/.claude.json`, `~/.codex/config.toml`, `~/.pi/agent/mcp.json`, `~/.gemini/config/mcp_config.json`, `~/.t3/userdata/server-runtime.json` | Apps the user already connected to other agents — reuse the exact stdio command or `localhost` Streamable HTTP MCP URL. | T3 Code (`127.0.0.1:3773/mcp`), `msgvault mcp`, `browse mcp` |
| **2. Standard Linux OS buses (zero setup)** | `busctl --user list` (`org.mpris.MediaPlayer2.*`, `org.freedesktop.Notifications`, PipeWire/PulseAudio, Hyprland sockets) | Media players (Spotify, Chromium, VLC, Firefox), window manager IPC, audio volume/mute, notifications. | Spotify + Chromium MPRIS (`14 ms`), Hyprland `.socket.sock` (`0.19 ms`) |
| **3. Installed `.desktop` files & webapps** | `~/.local/share/applications/*.desktop`, `/usr/share/applications/*.desktop` | Separates **Chromium/Omarchy webapps** (`omarchy-launch-webapp <url>` or `chromium --app=<url>`) from **native desktop apps** (Electron, GTK, Qt). | Google Messages, Google Calendar, Proton Mail, Gmail, Done |
| **4. Installed local CLIs / APIs** | PATH & user tool folders (`gog`, `gh`, `obsidian`, `todoist`, custom local HTTP servers) | Direct API wrappers that avoid browser latency altogether. | `gog` (Calendar/Gmail), local `done` HTTP server (`12 ms`) |

## 3. Routing Rule for Webapps vs. Native Apps

Omarchy's pattern of wrapping web services as Chromium `--app=` windows splits onboarding into three clean tiers:

1. **Direct API / local DB first (5–100 ms):** If a webapp already has a local API, SQLite archive, or official CLI/MCP (e.g., Done on `127.0.0.1:4777`, `msgvault` for Gmail+Proton Mail, `gog` for Google Calendar), connect directly and skip the browser completely.
2. **Shared Chromium profile via `browse` MCP second (100–300 ms):** If a webapp has no clean public API (Google Messages, live Proton Mail actions, arbitrary web apps), it already shares the user's signed-in Chromium profile. A single persistent `browse` MCP connection can run lightweight DOM/saved flows in background tabs without stealing focus or taking screenshots.
3. **Selective `rea` inspection last (native apps without APIs):** Reserve reverse-engineering (`rea`) for native apps that have neither D-Bus/MPRIS nor a public API (e.g., Signal Desktop's Electron/SQLCipher store, or deeper Spotify queue/search if Spotify Web API isn't used).

## 4. Real-World Friction Observed Today (Must Handle in Automated Onboarding)

1. **Single-threaded / quirky local HTTP servers:** Concurrent `asyncio.gather` requests to `done`'s local HTTP server stalled for ~3 seconds, while sequential requests on a single keep-alive connection ran in **12 ms**. Automated onboarding should run a 3-call latency smoke test (cold, warm sequential, concurrent) and automatically pick the fast, stable client settings.
2. **Token storage & OAuth UX:** Localhost Streamable HTTP MCP with RFC 7591 + OAuth 2.1 PKCE (like T3 Code) works cleanly and survives restarts once tokens are stored in `0600` JSON (`FileTokenStorage`), avoiding brittle CLI subprocess spawns (337 ms -> 22 ms). Onboarding should run OAuth consent once, verify `list_tools()`, and report the exact permission mode granted.
3. **Subtle CLI/config mismatches:** On this desktop, `t3` on `PATH` was older than the running server (`server-runtime.json` pointed to the matching versioned binary), and `msgvault` required `SSL_CERT_FILE` pointing to its Proton Bridge CA bundle. Onboarding adapters should probe runtime metadata files rather than assuming bare `PATH` binaries work out of the box.
4. **Never silently retry writes across transports:** Fallback from persistent MCP to CLI is safe for read-only lookups (`list`, `read`), never for mutating calls (`send`, `start`, `add`) where the first attempt may already have succeeded.
5. **User-facing safety preview during onboarding:** When onboarding generates or enables a new app adapter (especially via `rea` or an imported MCP server), it should present the read vs. write tool classification to the user once and lock writes behind Freefall's `confirm` tier by default — never auto-allowing newly discovered write tools.
6. **Single-window webapps & shared Chromium sessions:** Apps like Google Messages and WhatsApp Web only allow one active web session at a time. Reusing one persistent `browse mcp` stdio process across `BrowserProvider` and `MessagesProvider` (with `group="tandem"` isolation for browser tabs, an `flock` lockfile for single-window flows, and a detached `"Use here"` handback to the user's open Omarchy webapp window) prevents focus stealing and avoids fighting the user's open window.
7. **When `rea` says "stop and use a companion protocol":** Static `rea` analysis of Signal Desktop 8.36.0 (`bundles/main.js`, 187k AST nodes) confirmed zero local HTTP/WebSocket servers, zero D-Bus messaging endpoints, and OS-keychain-encrypted SQLCipher storage (`safeStorage`), while default Electron windows on Wayland expose only an empty shell over AT-SPI. Automated onboarding should recognize hardened apps like this and route them to an official/sanctioned companion protocol (`signal-cli` JSON-RPC daemon) instead of scraping empty accessibility trees or fighting encryption boundaries.

## 5. Implemented Scanner & Next Concrete Step

`tandem onboard --scan` ([onboard.py](onboard.py)) now runs the read-only 4-layer scan across agent MCP configs, OS buses, `.desktop` webapps/native apps, and local CLIs/web-flows, and `--write-manifest` emits a fail-closed starter manifest at `~/.config/tandem/native-apps.json` (every discovered MCP candidate starts with `"enabled": false` and empty `read_tools` / `confirm_tools` until reviewed).

Next concrete step: add a generic `ManifestMcpProvider` in `NativeHub` that loads user-approved entries from `~/.config/tandem/native-apps.json` and exposes each one through the same progressive-disclosure `native "help <app>"` surface and fail-closed `SafetyGate` classification.
