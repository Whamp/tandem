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
   Silero detects speech locally. During microphone input, partial
   Parakeet checks look for a stop command. Ordinary requests wait for
   the final transcript after a pause (352 ms by default). The planner
   can then execute commands while the rest of its reply is streaming.

3. **Persistent, prompt-cached line-streaming planner ([stream_planner.py](stream_planner.py)):**
   Terra, Go and Fireworks use Pi Durable by default. Install dependencies
   with `npm ci --prefix tandem/durable`. Use
   `--terra-transport codex` for the earlier Codex app-server session.
   Pi Durable sends the current and previous eligible screenshots by default.
   Set `--image-history 0` to disable planner images or `--image-history 1`
   for just the current screenshot. DeepSeek uses low reasoning with the
   provider's output allowance.
   All routes stream commands through the same execution loop.

4. **Unified execution loop ([continuous.py](continuous.py)):**
   `ContinuousLoop` executes every streamed command through Freefall's real
   `WireGate` (`SafetyGate`), `KillSwitch`, and mode rules (dry-run default,
   Background vs Drive consent, confirmations for destructive actions and T3
   writes). Execution receipts and newly changed frames feed straight back into
   the same cached thread on the next tick—no fixed 1.5 s settle sleeps, no
   per-step Jev verification round-trips, and automatic recovery when a control
   press fails or produces no change.

## Recovering a prior view

In continuous Pi Durable vision mode, the last image is current. Use it
for targeting. [Screenshot recovery](screenshot_recovery.py) labels the
current observation with the tick number, app and time relative to the
current frame. The same frame can appear on several ticks.

With at least two image slots, the planner sees a list of recent views
from this request. It can reply with a single line such as `recall 1`.
On the next tick the requested view precedes the current one. With the
default two slots this replaces the usual previous image. The loop ignores
any lines after recall in the reply. It still accounts for the model turn.
Recall costs another planning turn and consumes one of the normal ticks.

The recall list holds up to six observations including the current one.
It resets on each utterance and clears when the current image is missing
or marked as protected. It cannot read files, traces or arbitrary frames
from the desktop watcher. Earlier images in the normal Pi conversation
and the distinct views used to start a new thread have their own lifetimes.
Setting the image count to one or zero disables recall.

## Measuring waits in continuous voice mode

Use the following fields in the voice trace. Times are milliseconds from
end-of-speech detection unless the field says otherwise.

| Field | What happened |
| --- | --- |
| `first_action_ms` | First non-noop line from the planner, including a wait or a message |
| `first_input_ms` | Start of the first successful desktop executor call, after safety checks |
| `first_screen_change_ms` | First changed frame whose capture began after dispatch |
| `ticks[].feedback_ms` | Time spent waiting for a new frame after an input, including a possible timeout |
| `ticks[].recalled` | Observation requested for the next turn, or null |
| `total_after_detection_ms` | Request ended, including cleanup. Check the outcome separately. |

Two microphone timers start at the first voiced chunk of a confirmed
speech onset. `hearing_ms` ends when the status callback returns.
`interrupt_hold_ms` on an interrupted request ends when the loop holds
new outgoing input. It does not measure when already dispatched work stops.

A repaint can be unrelated to the action. Only the external VM grader
checks the actual outcome. Missing input or change times mean no such
event was recorded. For microphone requests, `endpoint_ms` measures
the interval between processing the last voiced chunk and starting final
transcription. `after_speech_ms` includes that interval in the input,
change and total times. This excludes audio device buffering and display
rendering. Local navigation shortcuts run outside this loop.

## Reading the desktop between requests

The loop takes a fresh look when a request arrives. It keeps the starting
window address while that window is still open in the same conversation.
After an app switch, a focus shortcut such as Ctrl+L or an invalid command,
Tandem stops executing lines from that reply. Pi Durable finishes the
turn in the same worker so the next decision has the conversation and
the execution receipts. Only the commands in the receipts ran. The
planner gets a fresh view before acting in the new window. This works
with one screenshot and does not require screenshot recall.

After typing, the loop samples the field until two frames agree or three
short checks have elapsed.

## One planner per listener

Pi Durable keeps one root conversation in memory. Speech onset stops
new input, cancels pending reads and aborts the current generation.
The next instruction uses the same worker. The old 24-turn and 55,000
input-token rotation thresholds still apply to plain Pi RPC. Pi Durable
uses the SDK's automatic context compaction. The image history limit
applies to provider requests independently of the conversation lifetime.

A cancelled generation may leave no assistant reply. The loop restores the
last interrupted request and posted actions on redirection. After worker
loss it supplies a bounded text record of the last eight requests, outcomes,
summaries and up to four recent posted actions per request. This fallback
can lose details. The session ends when the listener closes. No transcript
is read back from disk to start a new listener.

## Parallel work

The planner streams commands through Tandem. Pi has no direct desktop
tools. When the user names an app the loop includes its local command
reference on first use. This does not fetch any account data.

For example, compare today's schedule to the latest mail with two lines
in one reply.

```text
native "calendar today"
native "email recent"
```

Each line completes the safety check in order. Approved independent reads
start immediately, even while the model is generating more commands, with no
arbitrary read-count cap. Providers that issue mutable handles (or share one
browser bridge, such as `browser` and `messages`) are limited to one operation
per batch. Browser reads need an existing tab handle. After
a read batch the planner receives results in command order before it can
issue a dependent action. Writes, confirmations and desktop inputs remain
serial. Dry runs send no input or native calls.

When the user independently requested both operations, the planner can
start a speculative read while opening another app.

```text
prefetch "calendar today"
open "Write"
```

Only approved read operations qualify. A denial discards the launch.
After the switch, the planner gets the new view before targeting an input.
A popup or redirect must never inherit a pending keystroke.

Pi Durable can launch multiple read-only subagents concurrently per batch via
`consult "question"`, with no arbitrary subagent ceiling. By default
(`helper_mode="fork"`), each subagent runs as an in-process Pi Durable
`Conversation.fork()` inside the single root `worker.mjs` `Harness` (~1 ms, no
second Node process). Forked subagents keep the parent's system prompt and
OpenAI `prompt_cache_key` so providers reuse the warm prompt cache while
inheriting prior conversation context. Active frames already sent on the
current turn are reused without duplicating image payloads, and password-marked
frames strip all images (`hasFrame=false`). Per-conversation `UsageDoc` and
hook state keep compaction accounting isolated from concurrent forks, and
`abort` cancels a single fork by ID without disturbing the active turn or
sibling forks. It returns untrusted text and cannot operate the desktop.

`DurablePlanner` also exposes persistent fork handles (`branch()` /
`fork_turn(..., keep=True)`) and `adopt_fork(fork_id)` so Tandem can run
concurrent speculative branches inside the same worker, promote a winning fork
to become the active conversation (restoring root compaction and instructions),
and continue normal streaming turns directly from that fork while releasing
rejected sibling branches. `ContinuousLoop` enables speculative open branching by default
(`speculative_branching=True`) via [speculative.py](speculative.py), overlapping
next-tick planning with app-launch waits and adopting the branch (~1 ms) only
when deterministic window matching confirms the target app opened cleanly.
Pi Durable now enables non-blocking background compaction by default
(`backgroundTokens=32768`, `reserveTokens=16384`, `keepRecentTokens=20000`) and
retains all screenshots by default (`DEFAULT_IMAGE_HISTORY = None` / `--image-history all`)
to keep the prompt prefix append-only and cache-hot until background compaction
rolls older turns and screenshots into a text summary. With explicit
`--jev-screen`, the planner can use `inspect` alongside these reads to ask Jev
about a blocking dialog, input focus and completion in one request. The answers
are advisory. No confidence score grants permission to act.

Voice traces report the session and worker IDs, turn numbers, read spans,
peak concurrency and usage for the planner, subagents and decisions.
`usage.cost` combines [base-rate estimates](eval/vision_cost.py) with
reported decision costs. Missing call prices leave `base_usd` null,
with the available subtotal in `known_usd`. A subscription bill can differ.
See the [coordination checks](CONVERSATIONS.md#testing-session-continuity-and-parallel-work).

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
- When cold-idle without a wake word (`"Hey Tandem..."`), Jev checks
  whether the speech is addressed to Tandem if the Agent Vault launcher
  is available. Without that launcher, continuous Terra and Pi ignore
  such speech locally. A local navigation request also starts the 30 s
  follow-up window.

## Fallback

Pass `--legacy-loop` to `tandem.voice` to compare against the earlier
turn-based `SessionBrain` path.
