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
- “Open my calendar.”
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
Tandem releases held inputs when a request ends or you take over.
Background does not post keys or pixel clicks.

[The decision model](decisions.py) is Jev 1.16 on OpenRouter. It checks
whether speech is addressed to the assistant, whether a plan is stale and
whether the screen shows completion. When the planner writes a `point`
instruction it can also choose one control from the fresh Freefall table
(up to 150 entries) or decline. No word overlap is required. A choice
below 0.95 goes back to the planner. This threshold is provisional.
The safety gate uses Freefall's separate offline risk checks.

Audio stays local. Anyone within earshot can issue a command while the
microphone is on. Unmatched speech goes to Jev, including ambient speech.
Terra receives the focused window image, controls, window titles, app names,
previous request and current request. DeepSeek gets the text only. Jev can
receive focused window images and control labels in both modes. Screenshots
can contain private information. They capture the visible desktop rectangle,
including overlapping windows. Neither app isolation nor speaker identification
is provided. One follow-up can wait. Stop interrupts pending work and cannot
undo an action already sent.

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
a request to catch early corrections. Starting another request or turning off
voice clears that buffer. Only an explicitly saved correction includes it.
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
Agent Vault, or `scripts/tandem on --planner terra` for Terra on the Codex
subscription. Both use low effort. Both need Agent Vault for Jev.
The command line defaults to dry run and local matching only. Add
`--live` explicitly to act and `--ask-drive` to offer keyboard and pointer
access. Drive uses Zenity for approval, wtype for keys, hyprctl for pointer
movement and ydotool for clicks and scrolling.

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
