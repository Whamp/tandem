# Tandem

An open-source continuous voice-and-screen desktop agent for Linux/Wayland (Hyprland / Omarchy).

Tandem pairs a low-latency Wayland perception loop and local streaming voice front-end with persistent line-streaming planners, a progressive-disclosure native app hub, and reproducible evaluations—all behind a single safety gate, confirmation layer, and stop control.

[Try ten conversations on a disposable Omarchy desktop](tandem/CONVERSATIONS.md).
Tandem corrects a calculation, follows a changed menu selection and
recovers when a dialog takes focus. A separate check reads the QEMU display
each time Tandem says it is done.
[See the results and failures](tandem/CONVERSATIONS.md#live-measurements-on-december-19-2026).

## Architecture

1. **Continuous perception and execution loop**
   - [tandem/continuous.py](tandem/continuous.py) and [tandem/perception.py](tandem/perception.py): background frame watching and asynchronous accessibility polling pushed into the `FrameRing` only when pixels or focus change, with a pre-click pixel guard and password-field screenshot withholding.
   - [tandem/capture_daemon/](tandem/capture_daemon/): persistent Rust `wlr-screencopy` JPEG capture daemon for Wayland.
   - [tandem/hyprland.py](tandem/hyprland.py): direct Hyprland UNIX socket IPC for low-latency window and workspace queries and actions.

2. **Low-latency local voice front-end and spoken replies**
   - [tandem/speech.py](tandem/speech.py), [tandem/audio_filter.py](tandem/audio_filter.py), [tandem/calibrate.py](tandem/calibrate.py), [tandem/voice.py](tandem/voice.py), [tandem/speakable.py](tandem/speakable.py), [tandem/tts.py](tandem/tts.py), and [tandem/VoiceStatus.qml](tandem/VoiceStatus.qml): PipeWire audio capture, high-pass filter, adaptive noise-floor gate, Silero VAD, GPU Parakeet STT, mid-utterance stop detection, sentence-pipelined local Kokoro TTS with instant barge-in and self-echo protection, guided calibration, and a Quickshell status overlay.

3. **Persistent, prompt-cached line-streaming planners**
   - [tandem/stream_planner.py](tandem/stream_planner.py), [tandem/pi_planner.py](tandem/pi_planner.py), and [tandem/decisions.py](tandem/decisions.py): persistent Codex `app-server`, `pi --mode rpc`, and OpenAI-compatible/DeepSeek planners that stream command lines token-by-token so each line executes as soon as its newline arrives.

4. **Progressive-disclosure Native App Hub and onboarding**
   - [tandem/native_hub.py](tandem/native_hub.py), [tandem/mcp_client.py](tandem/mcp_client.py), and [tandem/onboard.py](tandem/onboard.py): exposes a compact 1-line-per-app catalog in the planner prompt instead of dumping raw MCP schemas, loads command cards on demand via `native "help <app>"`, binds opaque handles (`T1`, `D1`, `E1`, `M1`, `S1`, `G1`, `B1`), supports persistent stdio and OAuth 2.1 Streamable HTTP MCP servers, and provides read-only 4-layer discovery via `tandem onboard --scan`.
   - Built-in providers: T3 Code ([tandem/t3.py](tandem/t3.py)), Chromium background tabs and Google Messages ([tandem/native_browser.py](tandem/native_browser.py)), Google Calendar via `gog`, Email via `msgvault`, local task cards (Done), Spotify/MPRIS ([tandem/native_apps.py](tandem/native_apps.py)), Signal via `signal-cli` ([tandem/native_signal.py](tandem/native_signal.py)), and Executor MCP hubs ([tandem/native_executor.py](tandem/native_executor.py)).

5. **Reproducible offline and live evaluation harness**
   - [tandem/eval/](tandem/eval/): replay fixtures, control-selection studies, hosted decision-model comparisons, action-effect verification, workflow checks, and trace reporting.

## Execution & Control Model

- **Dry run is the default:** live input requires passing `--live` explicitly.
- **Direct live drive:** `--live` enters Drive mode directly with modal confirmation dialogs off so voice workflows stay fluid. Pass `--confirm` to opt into per-action confirmation prompts, `--background` for background-only controls, or `--ask-drive` for the interactive Drive consent dialog.
- **Instant stop control:** saying “Stop” or “Stop listening”, running `scripts/tandem off`, or triggering `KillSwitch` immediately interrupts active work, cuts off spoken playback, and releases held inputs.
- **Spoken replies on demand with barge-in:** spoken replies via local Kokoro TTS (`http://127.0.0.1:8880`) start off by default; say “Turn on text to speech” / “TTS on” or “Turn off text to speech” / “TTS off” anytime (or pass `--speak` to start with speech on). Speaking over Tandem cuts playback immediately.
- **Offline tests:** the pytest suite uses no network and sends no real desktop input.

## Quick Start

### 1. Install on Omarchy

Start in a Hyprland session with Git, uv, PipeWire, `parec` and Quickshell
(`qs`). In Handy, download **Parakeet Unified English 0.6B Q8**. Tandem
uses that model and Handy's Silero speech detector locally. For typed
input and pointer control, check that `grim`, `wtype`, `ydotool` and
`zenity` are on your path and that `ydotoold` is running. Cua Driver
(`cua-driver`) adds accessibility labels.

```sh
git clone https://github.com/Whamp/tandem.git
cd tandem
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev,tandem-voice]"
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_voice.py
```

### 2. Try a local dry run

Run `scripts/tandem on`, wait for **Listening**, then say “Open my
browser.” The indicator should show **Would open Browser**. Say “Stop
listening” and check that the indicator disappears. The command starts
a microphone listener for the current user. It installs no shortcut or
login service.

```sh
scripts/tandem status
# If still active, stop it before changing modes.
scripts/tandem off
```

If the indicator never appears, read the startup error with
`journalctl --user -u tandem-voice.service -n 30`. If speech is clipped,
try `scripts/tandem calibrate` with the listener off.

### 3. Try a conversation with Codex

For this example, use a signed-in Codex CLI with access to Terra. Check with
`codex login status`. On a fresh install you can use the continuous
Terra planner without Agent Vault or an OpenRouter key. Start on a
nonprivate desktop. The planner can receive transcripts, focused window
images, controls and open window titles, including in planner dry runs.

```sh
scripts/tandem on --planner terra --live
```

Wait for **Listening**. Say each line after the last result.

1. “Tandem, open Calculator and work out seventeen times twenty-three.”
2. “Actually, make that twenty-seven times twenty-three.”
3. “Stop listening.”

Look for **391**, then **621**. After 30 seconds of inactivity, start the
next planner request with “Tandem” or “Hey Tandem” again. Local app and workspace
commands still work without a wake phrase. Omit `--live` for a preview, add
`--confirm` to opt into per-action confirmation prompts, or add `--no-speak` to
keep replies visual-only.
For the default Terra transport, Pi Durable, install Node 24 or newer and run
`npm ci --prefix tandem/durable` and sign in with `pi auth login openai`.
Use `--terra-transport codex` for the earlier Codex app-server transport. Go and
Fireworks require Agent Vault. For a dry run, `scripts/tandem on --planner go`
selects Go Fast and `scripts/tandem on --planner fireworks` selects Fireworks
Standard. Pi Durable planners retain all screenshots across the conversation by
default (`--image-history all`) until non-blocking background compaction summarizes
older turns. Add `--image-history 0` for text only. See [voice mode](tandem/VOICE.md)
for other planners, spoken replies, data sharing and optional keybindings.

### 4. Optional capture and app discovery

The Rust capture daemon replaces repeated grim calls when available.
Both app discovery and saving a manifest are optional.

```sh
cargo build --release --manifest-path tandem/capture_daemon/Cargo.toml
scripts/tandem onboard --scan
scripts/tandem onboard --write-manifest
```

`onboard --scan` is read-only and strips env vars, headers, tokens, and URL query strings. Generated manifest entries default to `"enabled": false` until reviewed.

### 5. Optional local provider config (`~/.config/tandem/providers.json`)

Machine-local paths and calendar settings live outside Git at `~/.config/tandem/providers.json` (or the path in `TANDEM_PROVIDERS_CONFIG`). Providers remain cleanly unavailable when unconfigured.

```json
{
  "done": {
    "url": "http://127.0.0.1:4777",
    "token_path": "~/.config/tandem/done-token",
    "webapp_host": "tasks.example.com"
  },
  "calendar": {
    "gog_bin": "gog",
    "account": "you@example.com",
    "default_calendar": "primary",
    "calendars": {
      "primary": "primary"
    }
  },
  "messages": {
    "flows_dir": "~/.config/tandem/web-flows",
    "state_dir": "~/.local/state/tandem",
    "web_script": "~/.config/tandem/web"
  }
}
```

## Documentation

- [Continuous loop architecture](tandem/CONTINUOUS.md)
- [Voice mode, audio calibration, and demonstrations](tandem/VOICE.md)
- [Automated app onboarding and progressive disclosure](tandem/ONBOARDING.md)
- [Design overview](tandem/DESIGN.md)
- [Subscription and streaming planners](tandem/PLANNERS.md)
- [Live desktop results](tandem/DESKTOP.md)
- [Multi-step workflows](tandem/WORKFLOWS.md)
- [Disposable Omarchy VM checks](tandem/VM.md) and [live planner comparisons](tandem/VM.md#compare-planners)
- [Persistent sessions](tandem/SESSIONS.md)
- [Recovery and trace collection](tandem/RECOVERY.md)
- [Milestone 1: control selection](tandem/MILESTONE-1.md)
- [Milestone 2: action verification](tandem/MILESTONE-2.md)
- [Agent and fork guidelines](AGENTS.md)

## Credits and License

Tandem is licensed under the [MIT License](LICENSE). It was originally built on top of [Freefall](https://github.com/walidboulanouar/freefall) (MIT, Copyright (c) 2026 Freefall contributors), and its control-selection ideas were inspired by [localdive](https://github.com/EschatiaLabs/localdive) (Apache-2.0, reimplemented without copying source code).
