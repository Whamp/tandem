# Freefall voice control on Omarchy

Use the [quick start](../README.md#quick-start) for the first run.
In the checkout, run `scripts/tandem on --planner terra --live`
and wait for **Tandem | Listening**. On a fresh install, say “Hey Tandem”
at the start of a planner request. For the next 30 seconds you can follow
up without repeating the name. Pause between requests.

Say **“Stop listening”** or run **`scripts/tandem off`**. Super + Alt + V
is a personal shortcut on the development desktop. It works only if you
bind it yourself. Handy's dictation shortcuts still work separately.
The indicator appears even in Do Not Disturb. It changes from “Starting”
to “Listening” on the first audio frame, then shows “Hearing speech” and
the outcome. It disappears when listening ends.

Try these commands.

- “Hey Tandem, open my browser.”
- “Show me my tabs.”
- “Which tab is active?”
- “Open my calendar.” Then “Show me my week.” Then “What about next week?”
- “Show my messages.”
- “Switch to the browser and then switch to T3 Code.”
- “Go to workspace number three.”
- “Open Google Mail.” You can also name Proton Mail or Outlook.

## What runs when listening

With `--live` and a planner, Tandem starts directly in Drive mode without
confirmation dialogs so voice workflows run smoothly. Say “Stop” or
“Stop listening”, or run `scripts/tandem off`, to interrupt immediately at any
time. Pass `--confirm` to opt into per-action confirmation dialogs,
`--background` to restrict live mode to background/native actions without
keyboard or mouse Drive, or `--ask-drive` for the interactive Drive consent
dialog (stored until logout in `$XDG_RUNTIME_DIR/tandem/drive-consent`).

### Spoken replies and barge-in

Spoken replies start **off** by default so routine desktop actions stay silent.
Say **“Turn on text to speech”** (or **“TTS on”**, **“Unmute voice”**,
**“Speak replies”**) at any time to turn spoken replies on mid-session, and say
**“Turn off text to speech”** (or **“TTS off”**, **“Mute voice”**,
**“Stop talking”**) to mute them again—no keybinding or restart needed. Pass
`--speak` to start with spoken replies on, or `--no-speak` to disable TTS
completely.

When enabled, Tandem speaks `say` updates and final `done` replies aloud using a
local OpenAI-compatible Kokoro TTS server (`http://127.0.0.1:8880/v1/audio/speech`,
configurable via `--tts-url`, `--tts-voice`, and `--tts-speed`). Replies are
cleaned by [speakable.py](speakable.py) (~0.05–0.36 ms) and synthesized
sentence-by-sentence while streaming raw 24 kHz PCM into PipeWire (`pw-cat` with
30 ms latency), keeping time-to-first-audio around 200–300 ms on multi-sentence
replies. If the local Kokoro server is unavailable, Tandem falls back cleanly to
visual status updates.

Barge-in cuts off playback immediately on speech onset or `"stop"`. With
`--barge-in auto` (the default), Tandem checks whether PipeWire echo
cancellation (AEC) is active on the default mic source; on open speakers without
AEC, it raises the voice gate's RMS onset threshold during playback and drops
high-overlap self-echo transcripts while still letting near-field speech,
`"stop"`, and `"Hey Tandem"` break through immediately. Use
`--barge-in immediate` on headphones/AEC or `--barge-in off` to disable onset
cutoff.

Named app and workspace switches run locally through Freefall's gate
and executor, even without a wake phrase. For other requests the
[continuous loop](CONTINUOUS.md) uses a persistent planner, the same
gate, stop control and a fresh view of the desktop. It captures the
focused window with the Wayland daemon or grim and requests accessibility
controls from Cua Driver. It checks focus before posting input.
Drive supports typing, shortcuts, clicks, pointer moves, scrolling, drags and held keys or buttons.
For an accessible menu item in Drive, Tandem rechecks its name, position and
availability and clicks its center once. This handles menus that expose a
selection action that Cua Driver cannot activate directly.
Tandem releases held inputs when a request ends or you take over.
Background does not post keys or pixel clicks.

On hosts with `agent-vault-run`, Tandem can use [Jev](decisions.py) on
OpenRouter to decide whether speech without a wake phrase is addressed
to it after an idle period. Without that launcher, continuous Terra and
Pi ignore those requests locally and show a reminder. Saying “Hey Tandem”
or making a local navigation request starts the conversation. During
active work and for 30 seconds afterward the planner can receive speech,
including unrelated conversation.

In the continuous loop, `--jev-screen` explicitly enables optional batched
screen checks on OpenRouter. This can send the current focused image
and request text to Jev. It is off by default. A Pi Durable helper can
receive its analysis question and the current eligible image on the same
provider as the planner. Text-only mode suppresses these images. The
[parallel work guide](CONTINUOUS.md#parallel-work) covers the commands.

The older `--legacy-loop` uses Jev for additional control selection and
result checks. It requires the decision service even on the first request.

Audio stays local. Anyone within earshot can issue a command while the
microphone is on. When enabled, Jev can receive ambient speech as text.
The continuous Pi Durable planners can receive window titles, controls,
visible text, app names and speech. By default (`--image-history all`), they
retain every screenshot in the append-only conversation so provider prefix
caches stay hot until non-blocking background compaction summarizes older turns
and drops their screenshots.

Use `--image-history N` to cap per-request screenshots (choose `1` for only the
current view or `0` for text only). A missing or password-marked frame
suppresses planner images for that turn.
This option does not control separate Jev calls. Planners can receive visible Omarchy menu labels. The legacy loop can
send focused window images and control labels to Jev. Screenshots
can contain private information. They capture the visible desktop rectangle,
including overlapping windows. Neither app isolation nor speaker identification
is provided. One follow-up can wait. Stop interrupts pending work and cannot
undo an action already sent.

## T3 Code

With listening on, try a request and a follow-up. After an idle period,
prefix the first line with “Hey Tandem”.

- “In T3 Code, how many threads are running in the Tandem project?”
- “Check the latest thread in the Tandem project.”
- “Which model is running?”
- “Ask that thread to summarize its progress.”
- “Start a thread in the Tandem project to review the voice tests.”

The planner can list projects, find top-level threads by title or status,
read the six most recent messages, send a follow-up or start a thread.
It gets a short handle for each thread. A follow-up can refer to the last
thread read or the only result of a search. Ask for clarification if the
target is ambiguous. A thread lookup does not switch windows.

Freefall checks each `native` command. A send or launch displays the target
and message for confirmation. It can start real agent work. After submission,
Tandem reads the thread again to check for the message. An unverified result
means delivery is uncertain. Check T3 before trying again. In dry run, no T3
tool is called. T3 results can contain private text and are included in planner
context and configured traces.

[The T3 route](t3_route.py) offers Jev the configured project names and
available reads with each live speech check. A confident choice (at least
0.90 for the operation and any required project) can check a project's
latest thread, count running threads, or read the last thread again.
Uncertain and other requests use the full planner. Native reads still use
Freefall's gate, executor and stop control. The T3 receipt supplies the
result without waiting for the desktop to change.

For an overview, the indicator shows the returned thread title, status and
model while the planner summarizes the recent messages in one text call.
A follow-up may first show “Last check” from the previous read. A fresh
read replaces it. Counts and metadata require no planner call. The direct
route uses no screenshot. When the full planner uses T3, it pauses screen
updates while answering and rechecks the window before posting desktop input.

Voice traces report transcription (`stt_ms`), time queued behind another
request (`queue_ms`) and total time since detection (`total_after_detection_ms`).
On direct T3 reads, `last_check_ms` times a cached preview when present.
`first_result_ms` counts only fresh data. Each T3 step reports `lookup_ms`.
Add the 416 ms end-of-speech pause to estimate latency from the last
voiced frame. These clocks end at the indicator update, before panel rendering.

The [T3 adapter](t3.py) supports two [documented T3 interfaces](https://t3.codes/docs/outside-agents).

- **This desktop** uses T3's same-host CLI. Tandem prefers the installed
  version matching the running server. `~/.config/tandem/t3-projects.json`
  maps spoken project titles to T3 project IDs. The initial catalog came from
  `t3_project_list`. It is a snapshot. Add new projects to that file and restart
  listening to make them available.
- **Outside-agent MCP** uses an authenticated stdio bridge. To select it,
  put a JSON array of the bridge executable and arguments in
  `~/.config/tandem/t3-mcp.json`. The bridge owns authorization. Keep secrets
  out of this file. This mode fetches projects from MCP and uses
  `t3_thread_list`, `t3_thread_read`, `t3_thread_send` and `t3_thread_launch`.
  It does not retry a failed tool call through the CLI.

## Show Tandem a correction

1. Press **Super + Alt + X**. This interrupts the request and drops its queued
   follow-up. Wait for the orange **Learning from you** indicator.
2. Do the task yourself. With the microphone on, you can explain the steps
   aloud. During a demonstration speech becomes narration. It never goes to
   the planner.
3. Press **Super + Alt + X** again or say “Finish demonstration” to save.
   Say “Discard demonstration” or run `tandem teach --discard` to throw it away.
   An unfinished demonstration is discarded after two minutes or when
   you stop the active listener.

To teach a new workflow, say “Hey Tandem, let me show you how I sort my
mail” or run `tandem teach "How I sort my mail"`. This creates a standalone
example. The shortcut also works with the microphone off. It links the last
microphone request from this login if available. It never turns on the mic.
Use `tandem flag "opened the wrong tab"` for a failure note without recording.

With trace collection on, the voice service keeps the planner's initial view
and up to 32 recent views in memory. It samples for about five seconds after
a request to catch early corrections. If Tandem mistook a follow-up for
background speech, the buffer also holds the latest ignored transcript
since that request. Starting another request or turning off voice clears
the buffer. Only an explicitly saved correction includes it.

Negative timestamps precede the handoff. Pointer and shortcut events start
at the handoff. The recorder uses Linux input devices through evdev. It stores
mouse button positions, scroll ticks, shortcuts and navigation keys. It drops
ordinary typed characters. The screen sequence samples the focused window
several times a second, including after input. Fast transitions can be missed.
Accessibility labels arrive separately when Cua can read the window.

Screenshots, controls and spoken explanations can contain sensitive material.
Tandem skips password control labels and omits images of windows where it
detects a focused password field. Detection depends on the application.
Discard the demonstration if it contains anything you do not want saved.

The configured remote stores the timestamped JPEGs, accessibility information, gestures
and narration in a single `demonstration-*.jsonl` record. A correction also
has a `feedback-*.jsonl` failure label. Its `data.voice_id` identifies the
original request and `data.demonstration_id` identifies the correction.
A failed upload leaves a local copy under `~/.local/state/tandem/pending`.
Saving collects examples for future training. It does not update a model.

List today's corrections and replay a downloaded demonstration with FFmpeg.

```sh
rclone cat "my-remote:traces/$(date -u +%F)" --include 'feedback-*.jsonl' | jq '.data'
.venv/bin/python -m tandem.replay demonstration.jsonl correction.mp4
```

## App names

Edit `~/.config/tandem/apps.json` and restart listening to change spoken
names. Desktop uses the following aliases. An exact phrase takes
priority over an alias without “my” or “the”. If Parakeet drops the G from
“Gmail” and hears “open email”, Tandem asks which app. “Open my email”
selects Proton Mail. “Open Gmail” and “Open Google Mail” select Gmail.

```json
{
  "calendar": "Google Calendar",
  "schedule": "Google Calendar",
  "messages": "Google Messages",
  "my email": "Proton Mail",
  "my e mail": "Proton Mail",
  "protonmail": "Proton Mail"
}
```

Values must be names in [the destination list](intent.py). The desktop uses
Chromium and the installed Omarchy web app launchers. Tandem focuses an
existing matching window first. It stops if there are multiple matches and
none is active.

## Run and test

Use the project Python 3.12 environment, Handy's cached Parakeet Unified
English 0.6B Q8 model, `parec` on PipeWire, `hyprctl`, Cua Driver (`cua-driver`), and Quickshell (`qs`).
Handy supplies its speech detector at
`/usr/lib/Handy/resources/models/silero-vad-v6.2-F32.gguf`.
[scripts/tandem](../scripts/tandem) starts a transient systemd user service.
To add a Hyprland shortcut, bind the absolute path to that script with
`toggle --live --planner terra --ask-drive`. Without `--live` the command previews its plan.

```sh
uv pip install --python .venv/bin/python -e '.[dev,tandem-voice]'
scripts/tandem on
scripts/tandem status
scripts/tandem off
TANDEM_TRACE_BUCKET='' .venv/bin/python -m tandem.voice --wav example-16khz.wav
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_voice.py
```

WAV replay uses 16-bit PCM, detects each pause, and waits for each request
to finish before processing the next one. With the microphone, capture
continues during planning and verification. Use “stop listening” or the toggle
to interrupt. The continuous loop waits for 352 ms of silence by default. The legacy loop waits for 416 ms. Pauses can split one
request, and noise can delay it. The session loads the same GGUF file as
Handy once via transcribe.cpp. It never pastes via the clipboard.

For interactive development, `scripts/tandem on --planner go` uses Go Fast.
Add `--no-go-fast` for regular Go. For lower cost,
`scripts/tandem on --planner fireworks` selects Standard. Choose
`--fireworks-tier ultrafast` or `--fireworks-tier flex` to compare.
Use `scripts/tandem on --planner terra` for Terra through Pi on the
OpenAI subscription. Add `--terra-transport codex` for the Codex app-server.
These planners use low effort. Go and Fireworks require Agent Vault. Continuous Terra
can start without it on either transport. The legacy Terra loop uses Codex
and requires Agent Vault for Jev.
The command line defaults to dry run and local matching only. Add
`--live` explicitly to act and `--ask-drive` to offer keyboard and pointer
access. Drive uses Zenity for approval, wtype for typing and most keys,
hyprctl for pointer movement and ydotool for clicks, scrolling and Super
shortcuts. Super shortcuts need a running ydotoold and the Python evdev
package. They use Linux keycodes so Hyprland can tell Super+Space from
Super+Escape. See the [desktop checks](CONVERSATIONS.md) for a way to try
these controls inside a disposable VM.

[Trace collection](RECOVERY.md) includes attempted requests, source,
transcript, planner context, command lines, decisions, outcome and timings.
These can include typed text and app content. Voice traces exclude raw audio and screenshots. Saved demonstrations include screenshots.
Configure a remote destination via `TANDEM_TRACE_BUCKET`. Use `TANDEM_TRACE_BUCKET=''` with
the foreground Python command for private tests. The systemd service reads
the saved setting. Use `journalctl --user -u tandem-voice.service` for status.

## Earlier desktop feedback and detection fix

The original detector could treat room noise as speech for the entire
session. Handy’s Silero detector now locates speech boundaries. Parakeet
still does all transcription. An isolated PipeWire replay with added noise
verified “Hey Tandem, open my browser” against the actual Chromium window
and shut down on “stop listening”. The intervening “T3 Code” was transcribed
as “T3 cone” and produced no action. The original microphone sessions did
not save audio, so the reason for a specific missed phrase remains uncertain.

## December 17 desktop check before the detection fix

Synthesized speech through a temporary PipeWire input opened or focused
Google Calendar, Google Messages and T3 Code, then stopped listening. With
windows already open, the three switches verified about 0.61–0.64 seconds
after the last voiced samples, including the pause and input buffering.
Separate WAV replays launched Calendar and Messages and switched between
Chromium and T3 Code. Dry runs tried both subscription planners. Both
declined a combined calendar and send request. They disagreed on “open the
code editor from T3”. These are smoke tests. They do not measure accuracy
on the speaker's voice, conversations or a noisy room.

### Speech replay limits

A separate local check ran four eSpeak NG US voice settings with and without
added noise. Each pass used the same eight navigation requests, three
non-actions and one stop phrase. The detector and Parakeet processed 96
clips. The local matcher returned the expected destinations on 47 of 64
navigation requests. The other 17 produced no destination. All 24
non-actions stayed idle and 7 of 8 stop phrases were recognized. One noisy
“stop listening” became “stop loosening”. Use the shortcut if the
indicator stays visible.

“Gmail” often became “email”, and “three” sometimes became “free”. We added
support for “Google Mail” and “workspace number” followed by digits or
number words. In a follow-up, “go to workspace number three” worked on
all eight variants, and “open Google Mail” on five. The original misses
still count. These variations reuse the same synthesizer and phrases.
They do not estimate a real room's false activation rate.

Local replay scripts, per-clip transcripts and outcomes are under
`~/.local/state/tandem/voice/2026-12-17/` on desktop. The initial set is
`eval.json`, and the later wording check is `alt2.json`. Each row has the
voice, noise flag, text, expected destinations, transcripts and selected
destinations. These files contain synthesized speech only.
