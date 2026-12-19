# Freefall voice control on Omarchy

Press **Super + Alt + V** once on desktop and wait for **Tandem | Listening** at the top of the screen.
Speak without holding a key or saying a wake word. Pause between requests.
Press the same shortcut again or say **“Stop listening”**. The listener stays
off across login. Handy's dictation shortcuts still work separately.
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

The desktop shortcut enables live actions. On the first activation, a
dialog asks for keyboard and pointer control (Freefall Drive mode). Allow
remembers the choice in `$XDG_RUNTIME_DIR/tandem/drive-consent` until logout.
Cancel uses Background mode for this activation. This still allows app
switches and accessible control actions. Stop listening and remove that
file to revoke Drive access sooner. Freefall separately asks for confirmation
when an individual command needs it. Cancel is the default.

Named app and workspace switches still run locally through Freefall's gate
and executor. For other speech, the [Omarchy client](desktop.py) uses
Freefall's SessionBrain, instant commands, streaming planner, safety gate,
executor, stop handling and result checks. It captures the focused window
with grim and reads its visible controls through Cua Driver while a task is
active. It refreshes after each action. It checks focus before posting input.
Drive supports typing, shortcuts, clicks, pointer moves, scrolling, drags and held keys or buttons.
For an accessible menu item in Drive, Tandem rechecks its name, position and
availability and clicks its center once. This handles menus that expose a
selection action that Cua Driver cannot activate directly.
Tandem releases held inputs when a request ends or you take over.
Background does not post keys or pixel clicks.

[The decision model](decisions.py) is Jev 1.16 on OpenRouter. It checks
whether speech is addressed to the assistant, whether a plan is stale and
whether the screen shows completion. The listening check sees the prior
request to recognize short follow-ups. Result checks include the window
title before and after the request so Jev can compare dates and views.
In live mode the speech check also
asks if one control press or a T3 lookup can answer the entire request.
Jev can choose a control for a direct request like “Click the highlighter”
or a planner's `point` instruction from the fresh Freefall table
(up to 150 entries) or decline. No word overlap is required. A choice
below 0.95 goes back to the planner. A direct press also needs at least
0.95 confidence that the user requested one press. Freefall applies its
normal gate and confirmations. After a direct press, Tandem checks the
new screen and accessible values. Unchanged pixels or a completion score
below 0.95 leave the outcome unverified. It never retries that press.
These thresholds are provisional.

When listening live, Tandem starts a local accessibility lookup during
transcription if idle and outside a T3 follow-up. It can share that read
only while it is still in progress and the window matches. A queued
follow-up waits for new state. Background talk does not trigger screenshot
capture through this path. Parakeet uses one CPU decoder thread with a
GPU encoder and up to four threads on CPU-only machines.

Audio stays local. Anyone within earshot can issue a command while the
microphone is on. Unmatched speech goes to Jev, including ambient speech.
Terra receives the focused window image, controls, window titles, app names,
previous request and current request. DeepSeek gets text by default. That
can include text read locally from the focused window when accessible
controls are missing. With `--vision`, the selected DeepSeek provider
also receives the current eligible screenshot on every planning turn,
even if unchanged. A fresh session can include up to three earlier
screenshots. Planners can receive visible Omarchy menu labels. Jev can
receive focused window images and control labels in both modes. Screenshots
can contain private information. They capture the visible desktop rectangle,
including overlapping windows. Neither app isolation nor speaker identification
is provided. One follow-up can wait. Stop interrupts pending work and cannot
undo an action already sent.

## T3 Code

Turn on listening with **Super + Alt + V**. Try a request and a follow-up.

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
The desktop command is a link to [scripts/tandem](../scripts/tandem).
It starts a transient systemd user service. The Hyprland binding runs
`tandem toggle --live --planner terra --ask-drive`. Without `--live` the command previews its plan.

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
to interrupt. Tandem waits for 416 ms without detected speech. Pauses can split one
request, and noise can delay it. The session loads the same GGUF file as
Handy once via transcribe.cpp. It never pastes via the clipboard.

Use `scripts/tandem on --planner go` for DeepSeek on OpenCode Go via
Agent Vault, or `scripts/tandem on --planner terra` for Terra through Pi on the OpenAI
subscription. Use `--terra-transport codex` for Codex app-server. The legacy loop still uses Codex. Both use low effort. Both need Agent Vault for Jev.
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
