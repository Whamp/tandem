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

2. **Low-latency local voice front-end**
   - [tandem/speech.py](tandem/speech.py), [tandem/audio_filter.py](tandem/audio_filter.py), [tandem/calibrate.py](tandem/calibrate.py), [tandem/voice.py](tandem/voice.py), and [tandem/VoiceStatus.qml](tandem/VoiceStatus.qml): PipeWire audio capture, 150 Hz high-pass filter, adaptive noise-floor gate, Silero VAD, GPU buffered streaming Parakeet STT, mid-utterance stop detection, guided ambient/voice calibration, and a Quickshell status overlay.

3. **Persistent, prompt-cached line-streaming planners**
   - [tandem/stream_planner.py](tandem/stream_planner.py), [tandem/pi_planner.py](tandem/pi_planner.py), and [tandem/decisions.py](tandem/decisions.py): persistent Codex `app-server`, `pi --mode rpc`, and OpenAI-compatible/DeepSeek planners that stream command lines token-by-token so each line executes as soon as its newline arrives.

4. **Progressive-disclosure Native App Hub and onboarding**
   - [tandem/native_hub.py](tandem/native_hub.py), [tandem/mcp_client.py](tandem/mcp_client.py), and [tandem/onboard.py](tandem/onboard.py): exposes a compact 1-line-per-app catalog in the planner prompt instead of dumping raw MCP schemas, loads command cards on demand via `native "help <app>"`, binds opaque handles (`T1`, `D1`, `E1`, `M1`, `S1`, `G1`, `B1`), supports persistent stdio and OAuth 2.1 Streamable HTTP MCP servers, and provides read-only 4-layer discovery via `tandem onboard --scan`.
   - Built-in providers: T3 Code ([tandem/t3.py](tandem/t3.py)), Chromium background tabs and Google Messages ([tandem/native_browser.py](tandem/native_browser.py)), Google Calendar via `gog`, Email via `msgvault`, local task cards (Done), Spotify/MPRIS ([tandem/native_apps.py](tandem/native_apps.py)), Signal via `signal-cli` ([tandem/native_signal.py](tandem/native_signal.py)), and Executor MCP hubs ([tandem/native_executor.py](tandem/native_executor.py)).

5. **Reproducible offline and live evaluation harness**
   - [tandem/eval/](tandem/eval/): replay fixtures, control-selection studies, hosted decision-model comparisons, action-effect verification, workflow checks, and trace reporting.

## Safety Guarantees

- **Dry run is the default:** live input requires passing `--live` explicitly.
- **Single safety boundary:** every action—including native app commands—goes through the `SafetyGate`, confirmation prompts, executor, and `KillSwitch`.
- **Fail-closed native permissions:** read-only discovery and local media controls can run directly, state-changing or outbound actions require confirmation, and unknown verbs are denied.
- **Picker confidence never bypasses safety:** high selection confidence only means "this is the control named," never "this action is safe."
- **Sensitive screen protection:** password fields withhold screenshots from planners and skip password control labels.
- **Offline tests:** the pytest suite uses no network and sends no real desktop input.

## Quick Start

### 1. Install and run offline tests

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_*.py
```

For local voice support (Parakeet STT via `transcribe-cpp` and `evdev`):

```sh
uv pip install --python .venv/bin/python -e ".[dev,tandem-voice]"
```

### 2. Build the persistent Wayland capture daemon (optional, Hyprland/Wayland)

```sh
cargo build --release --manifest-path tandem/capture_daemon/Cargo.toml
```

### 3. Discover apps and calibrate audio

```sh
scripts/tandem onboard --scan
scripts/tandem onboard --write-manifest
scripts/tandem calibrate
```

`onboard --scan` is read-only and strips env vars, headers, tokens, and URL query strings. Generated manifest entries default to `"enabled": false` until reviewed.

### 4. Run Tandem

```sh
# Terra uses Pi RPC with low thinking. Sign in with pi auth login openai first.
scripts/tandem on --planner terra
# Alternatively, use Fireworks Nexus with low reasoning effort in dry run.
scripts/tandem on --planner fireworks
# Share eligible screenshots with OpenCode Go Flash Fast in dry run.
scripts/tandem on --planner go --go-fast --vision

# Live mode with confirmation-gated keyboard/pointer Drive consent
scripts/tandem on --live --planner terra --ask-drive

# Check status or stop
scripts/tandem status
scripts/tandem off
```

Pass `TANDEM_TRACE_BUCKET=''` when running `python -m tandem.voice` for private local runs without trace uploads.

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
