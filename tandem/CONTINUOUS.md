# Continuous perception and execution loop

Tandem's voice mode (`--planner terra` or `--planner go`) now runs on a single
continuous perception and execution loop inspired by Skydive, replacing the
fragmented turn-based router and per-request cold planner sessions.

## Architecture

1. **Continuous local perception ([perception.py](perception.py)):**
   `ScreenWatcher` polls the focused Hyprland window and `grim` (1024 px max
   dimension, ~30 ms per capture) in the background, pushing frames into
   Freefall's `FrameRing` only when pixels or the active window change. A
   separate asynchronous loop reads Cua accessibility controls (~480 ms)
   while screenshots continue. Focused password fields mark the frame so
   screenshots are withheld from the model.

2. **Streaming local speech ([speech.py](speech.py)):**
   `speech_events` pairs Handy's Silero VAD with Parakeet's native GPU buffered
   streaming (`ParakeetBufferedStreamOptions(chunk_ms=160, right_ms=80)`).
   Audio is fed every 320 ms during speech so stop commands fire mid-utterance
   without waiting for silence, end-of-speech pause drops to 288 ms (9 frames),
   and finalization decodes only the trailing tail (~70 ms).

3. **Persistent, prompt-cached line-streaming planner ([stream_planner.py](stream_planner.py)):**
   `PersistentTerraSession` keeps one locked-down Codex `app-server` thread open
   across turns (`gpt-6.1-terra`, `serviceTier="fast"`, `effort="low"`,
   `dynamicTools=[]`, all MCP servers and shell tools disabled and verified).
   Prompt caching stays above 90% across ticks, unchanged screenshots are
   omitted on follow-up ticks, and `item/agentMessage/delta` streams Freefall
   command lines token-by-token so each line executes the moment its newline
   arrives.

4. **Unified execution loop ([continuous.py](continuous.py)):**
   `ContinuousLoop` executes every streamed command through Freefall's real
   `WireGate` (`SafetyGate`), `KillSwitch`, and mode rules (dry-run default,
   Background vs Drive consent, confirmations for destructive actions and T3
   writes). Execution receipts and newly changed frames feed straight back into
   the same cached thread on the next tick—no fixed 1.5 s settle sleeps, no
   per-step Jev verification round-trips, and automatic recovery when a control
   press fails or produces no change.

## Reading the desktop between requests

The loop takes a fresh look when a request arrives. It keeps the starting
window address while that window is still open in the same conversation.
After an app switch, a focus shortcut such as Ctrl+L or an invalid command,
it discards the rest of the reply and plans again. A line that types a path
can depend on the previous line putting focus in the address field. After
typing, the loop samples the field until two frames agree or three short
checks have elapsed.

The [desktop reader](desktop_text.py) reports the Omarchy menu above the
focused application, including the open menu and highlighted row. Accessible
controls show focus, selection and dialog membership. A text planner waits
up to 600 ms for the first accessibility result on a new window. It skips
OCR if that check times out. When there are no controls, the reader can
use local Tesseract with English data on the active window. It runs only
on active turns and skips password-marked frames. For a GTK dialog with
one entry, it reads the label and the field separately. In Files it looks
for the search hint inside the highlighted bar. OCR can misread letters.
The shortcuts and crops assume stock Omarchy applications and layouts.
Window text is untrusted input to the selected provider.

See the [Omarchy conversation checks](CONVERSATIONS.md) for examples and
independent checks of the result.

## Quota and idle discipline

- While idle and silent, zero model calls occur; only the local screen watcher
  and Silero VAD run.
- After an interaction (including fast local app/workspace switches), a 30 s
  warm window routes follow-ups directly to the cached Terra thread, which
  replies `noop` for unrelated chatter.
- When cold-idle without a wake word (`"Hey Tandem..."`), a fast Jev check
  filters ambient room speech before waking Terra or sending a screenshot.

## Fallback

Pass `--legacy-loop` to `tandem.voice` to compare against the earlier
turn-based `SessionBrain` path.
