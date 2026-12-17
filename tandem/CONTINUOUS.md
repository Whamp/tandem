# Continuous perception and execution loop

Tandem's voice mode (`--planner terra` or `--planner go`) now runs on a single
continuous perception and execution loop inspired by Skydive, replacing the
fragmented turn-based router and per-request cold planner sessions.

## Architecture

1. **Continuous local perception ([perception.py](perception.py)):**
   `ScreenWatcher` polls the focused Hyprland window and `grim` (1024 px max
   dimension, ~30 ms per capture) in the background, pushing frames into
   Freefall's `FrameRing` only when pixels or the active window change. A
   separate asynchronous loop reads Cua accessibility controls (~480 ms) so
   slow or empty AT-SPI trees never stall screenshots or execution. Focused
   password fields mark the frame so screenshots are withheld from the model.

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
