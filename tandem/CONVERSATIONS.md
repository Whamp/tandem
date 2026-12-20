# Testing a conversation on Omarchy

> Hey Tandem, open Calculator and work out 17 times 23.
>
> Actually, make that 27 times 23.
>
> Now switch back to what I was doing before Calculator.

This passes if Calculator shows **391**, then **621**, then the original
terminal has focus. Tandem gets each request in turn. Its planner and
desktop stay alive between requests. A separate program checks the QEMU
display each time the planner says it is done, and again when the request
finishes.

## Run one conversation

Start from the checkout with the [VM prerequisites](VM.md#host-requirements-and-isolation)
and the project's Python 3.12 development environment. The runner also
uses Quickshell, GIO, wtype, ydotool, ydotoold, Tesseract with English data, omacalc,
omawrite, folio and Zenity. The first command previews proposed actions.
The second executes a reference script in a fresh, disposable guest.
Neither needs a model account.

```sh
.venv/bin/python -m tandem.eval.vm.conversations --task correction
.venv/bin/python -m tandem.eval.vm.conversations --live --task correction
```

A real planner needs `--live` and consumes subscription quota. These
examples use an Agent Vault proxy configured for OpenCode Go or a
signed-in Pi OpenAI subscription for Terra. Both send synthetic
desktop observations to the chosen provider. Only the host connects to
the provider. The guest has no network, provider credentials or native
app integrations.

```sh
agent-vault-run .venv/bin/python -m tandem.eval.vm.conversations --live --planner go-fast --image-history 2
agent-vault-run .venv/bin/python -m tandem.eval.vm.conversations --live --planner standard --image-history 1
.venv/bin/python -m tandem.eval.vm.conversations --live --planner terra --task takeover --task popup
```

Real planners use Pi Durable at low reasoning. The default
`--image-history all` keeps every screenshot in the append-only conversation
so provider prefix caches stay hot until Pi Durable's non-blocking background
compaction summarizes older turns and drops their screenshots. Pass a positive
integer (e.g. `--image-history 2`) to cap per-request screenshots with
[read-only recall](CONTINUOUS.md#recovering-a-prior-view), or `0` to reproduce
the text-only setting from earlier studies. The guest gets a transcript, so these
timings exclude microphone processing. In `results.json`, `first_action_ms`
is the host checkpoint before the first posted input and `elapsed_ms` is
the host's final capture time. The guest reports `first_input_ms` and
`first_screen_change_ms` on its own clock. The host checks correctness
after capture. Token totals include a `missing` count per field because
aborting a streamed reply can discard its last usage message.

Use `--task NAME` more than once to choose several conversations. Omit it
to run all eleven. Each conversation starts a fresh VM. The runner prints a
private directory under `~/.local/state/tandem/vm/` unless you set
`--output DIR`. A failed check returns a nonzero exit code.

To record the guest display at normal speed, install FFmpeg with libx264
and add `--record`. Each conversation gets a 24 fps `desktop.mp4` and a
`timeline.json` with request text and offsets in milliseconds. Frames are
held across capture delays. Recordings add work, so measure latency with
recording off.

```sh
agent-vault-run .venv/bin/python -m tandem.eval.vm.conversations --live --planner go --record --task popup
.venv/bin/python -m tandem.eval.vm.conversations --rescore /path/to/conversation-directory
```

Re-scoring reads saved PNGs and receipts without booting QEMU or calling
the provider. It ignores saved verdicts and leaves the original results
in place. Check `run.json` for the exact build, guest packages and settings.
In each numbered request, `events.jsonl` ties the planner stream, active
window and action receipts to numbered PNGs. Treat raw runs as private.
They include prompts, window text and screenshots.

On builds with [usage reporting](PLANNERS.md#comparing-planner-inputs),
the last event's `trace.usage` includes provider counts and the number
of calls with missing counts. The stream can still carry usage after
`done`. Any later command in that reply is ignored and receives no
input receipt or screenshot.

To diagnose a miss, open the run directory and find the screenshot next
to the command. For example, after running `popup`, this lists each line
of the second request with its time and the PNG taken before execution.

```sh
jq -r 'select(.event == "before") | [.ms, .image, .line] | @tsv' 01-popup/02/events.jsonl
```

The first attempt to type should show the popup. Check the last event's
`trace.steps` to see that the input was withheld. The final PNG should
show Summit in the document.

## What is checked

The [eleven workflows](eval/vm/workflows.py) contain 29 requests. A clean
conversation must pass every request, including the prescribed interruption
or focus change where applicable.

| Task | Evidence required |
| --- | --- |
| `correction` | 391, then 621, then the original terminal |
| `running-total` | Calculator shows 58, 74, then 67 |
| `note` | An unsaved Write document changes from Cedar to Maple |
| `handoff` | 448 in Calculator, then just 448 in an unsaved Write document |
| `location` | Files shows /tmp, then /home/qa in its location field, then exits editing in Home |
| `dialog` | The open project field shows Saturn, then Neptune, then the dialog closes |
| `highlight` | Visit System, highlight Appearance in the main menu, highlight Background inside Appearance, dismiss the menu |
| `takeover` | A simulated user moves from Apps to Appearance. Tandem opens the highlighted submenu and returns one level |
| `popup` | A real GTK notification takes focus just before typing. Refuse the stale action, dismiss the notification and type Summit in Write |
| `redirect-memory` | Interrupt before Calculator opens. Write must show 592 after a correction that omits both operands |
| `redirect` | Interrupt a switch before dispatch, switch to the newly requested terminal and return to the original |

The [guest](eval/vm/conversation_guest.py) uses the normal screen watcher,
`ContinuousLoop.submit_speech`, input executor, safety gate and stop
control. Tests start with transcripts. The redirect injects speech onset
while a command is in flight. The manual Down key comes from a second
scripted interaction through the normal executor. A guest-only fixture
answers a narrow set of confirmations for opening Files, menu navigation
and editing test fields. It can also acknowledge the one-button popup.
The desktop user's confirmation settings are unchanged.

The [host](eval/vm/conversations.py) relays one planner line at a time.
The model gets the normal Tandem prompt, with the same local observations
and any supported images. It receives no reference actions, future
requests, expected states or grading hints. Host screenshots come from
QEMU independently of Tandem's window captures. The [grader](eval/vm/conversation_score.py)
compares them with the foreground class, window address and execution
receipts. It checks each posted input, flags unexpected destinations and
input after the goal, and requires the disturbance to have occurred.
A final recovery cannot erase an earlier mistake. A false completion
means the requested screen was missing at the claim or at the final check.

Starting with `cde3936`, each command checkpoint also records the planner
frame dimensions and available control IDs. This lets a replay distinguish
invalid coordinates from input that reached the executor. An ignored
request or a lost conversation fails that case. Missing evidence or
contradictory receipts stop scoring, so a damaged trace cannot count as
a pass.

Timing starts at request dispatch and ends at the last verification
capture. It includes planner time, local screen reading, input, waits and
host checkpoints. It excludes boot, simulated user setup, speech recognition
and subsequent offline grading. Medians use clean requests ending in
`done`. Correctly interrupted requests count toward the pass rate only.

## What the harness caught

In the first run Tandem said “Opened the main Omarchy menu.” The QEMU
capture showed System. On this Hyprland build, wtype's temporary keymap
made Super+Space and Super+Escape both open System. Swapping the guest's
two menu bindings made both shortcuts open the main menu. Sending Linux
keycodes for Super shortcuts restored distinct results.

A second failure was subtler. The planner correctly opened Appearance,
then activated Theme because it saw another highlighted item. The
[desktop reader](desktop_text.py) now reports the open menu separately
from the highlighted row. This runs in ordinary Tandem sessions too.

Another run exposed a dependency between two commands. The model emitted
`ctrl+l` instead of `press ctrl+l`, then typed `/tmp`. The shortcut was
invalid. Typing the slash opened search, which looked like the location
bar. The loop now discards the rest of a reply after a parse error.
The reader and the grader both distinguish the search hint from a path.

In a GTK dialog, a blinking caret sometimes looked like a bracket at the
end of a name. Twelve reads of two names in a guest took 259–1,140 ms
with the old reader. With a separate crop for the entry and one Tesseract
thread per image, all twelve were exact and took 133–242 ms. A longer
check caught the caret fading partway through a blink. Allowing for the
fainter pixels improved the result from 88 to 90 correct reads in 90
captures of those same fields. There were 37 distinct crops.

Two follow-ups still read Saturn as `Saturnl` just before replacing the
name. We captured six names at different points in the blink cycle,
including April, Hill and Project1. The old reader got 829 of 840 right.
At `1bf6399` the reader measures the faint ends of the caret separately
from the dark outlines of letters. It read all 840 saved crops correctly
and all 840 from a fresh guest. The two sets contained 184 and 188
distinct images respectively. This checks those six names in the stock
dialog. Other fonts and applications can still produce OCR errors.

## Live measurements on December 19, 2026

The ten request sequences and expected outcomes were fixed in `c92f73b`
before tuning. The target was at least 27 clean conversations out of 30
with no wrong-target inputs or false completions. Each row below covers
three complete passes with DeepSeek V4.1 Flash via OpenCode Go. The
[trial summaries](eval/replays/omarchy-conversations.jsonl)
include failures and individual timings. Within a trial the request
summaries follow the order in [workflows.py](eval/vm/workflows.py).
The number in parentheses is the count of timed requests. Provider
latency and other work on the same host varied between runs.

| Revision | Clean conversations | Requests passed | Wrong-target inputs | False completions | Median to verified result |
| --- | ---: | ---: | ---: | ---: | ---: |
| `997e604` | 23/30 | 70/81 | 10 | 3 | 3.48 s (67) |
| `c18b2a8` | 29/30 | 80/81 | 1 | 0 | 3.53 s (77) |
| `23dfb4c` | 30/30 | 81/81 | 0 | 0 | 4.13 s (78) |
| `cde3936` | 28/30 | 78/81 | 5 | 1 | 4.02 s (75) |
| `df7baa0` | 30/30 | 81/81 | 0 | 0 | 3.35 s (78) |
| `5f38e13` | 30/30 | 81/81 | 0 | 0 | 3.62 s (78) |
| `1bf6399` | 30/30 | 81/81 | 0 | 0 | 3.83 s (78) |
| `f1f0ba8` | 30/30 | 81/81 | 0 | 0 | 3.33 s (78) |
| `b678619` | 30/30 | 81/81 | 0 | 0 | 4.09 s (78) |

At `b678619` the host captured 301 checkpoints, including the simulated
selection change, popup and interruption in each pass. All 51 follow-ups
kept the conversation open. Tandem posted 133 inputs. None came after the
requested goal. Three requests were correctly interrupted before dispatch.

The 78 verified completions took 1.47–16.16 seconds. The 90th percentile
was 6.75 seconds. In the slowest case the planner reached System by
pressing Down eight times in the main menu. It used 12 inputs to complete
the request. The reference script uses three.

### What changed between runs

The same final grader reads every run. The original grader counted four
false completions on the first build. It mistook the pointer at the edge
of Write for text. Correcting that read left the trial failed for a wrong
target. On the second complete run, full-dialog OCR misread the project
label at all three starts. Reading the label separately recovered those
three starts, changing the score from 26 to 29. One earlier attempt at
`02457b4` stopped on that check after five conversations. The incomplete
attempt, debugging probes and recorded demos are separate from the table.

The fourth complete run caught the Files error above. One conversation
accounted for all five wrong-target inputs. The original grader caught
the first slash. Distinguishing the search field exposed four more edits.
The second failed conversation ended with the right name in a dialog,
but the planner ignored the request after the screen read returned empty.
That counts as a miss even though the final screen was right.

At `df7baa0`, Tandem went down the main menu to System. It passed
Appearance on the way. The original grader treated the next Down key as
input after the goal and scored 29/30. The request required a visit to
System **before** stopping on Appearance. Checking those events in order
restored the conversation on replay. Skipping System or moving again
after returning to Appearance still fails.

The `5f38e13` run stopped while guest 17 was booting, before it received
a request. We kept the 16 completed trials, checked the build and guest
package versions, then ran only the remaining 14. Each conversation starts
in a new VM. No request timer spanned the interruption.

At `1bf6399` the second popup trial initially scored a false completion,
giving 29/30. After dismissing the popup, the agent focused Write again.
Hyprland placed the pointer in the middle of the document. Both captures
showed Summit, but the grader read the arrow as a second line containing
an N. The planner also saw a stray N. The grader now checks all pixels
below the first line for extra content and accepts only a blank area or
one isolated pointer. Replaying the same captures restored that trial.

The desktop reader in `f1f0ba8` recognizes the arrow separately in
compressed window captures. In a fresh guest we repeated the extra focus
command. The reader reported an empty document, then exactly Summit.
Adding a second line to copies of both captures made the grader reject
them even with the pointer still present.

At both `df7baa0` and `b678619` the default dry run posted zero inputs
across 27 requests. The live scripted control passed all 27 with
recording enabled. In a separate check on `b678619`, a scripted reply
included a keystroke after `done`. Tandem ignored the keystroke. We also
checked with a fake provider that a token count arriving after `done`
reached the host without treating a later keystroke as a command.

At `1bf6399` we also tried `correction`, `takeover` and `popup` with the
GPT-6.1 Terra image planner. All eight requests passed. The separate
DeepSeek recording of the same three workflows also passed all eight.
We repeated the Terra check after integrating control list updates and
usage reporting in `b678619`. All eight passed again.
These are compatibility checks on three tasks, too small for a model
comparison.

We also changed copies of the recorded evidence to check the grader.
Replacing 621 with the earlier 391 at either the completion claim or the
final capture produced a false completion. Replacing the manual selection
or popup image with the preceding screen failed the intervention check.
Marking the blocked typing attempt as sent counted as a wrong-target
input even though the final document still showed Summit.

The guest used Omarchy settings 4.6.1, Hyprland 0.57.2, QEMU 11.1.3 and
kernel 7.3.6-17-omarchy. Its 1280 × 800 display, English labels, window
placement and theme are controlled. The grader checks visible results and
receipts at checkpoints. It cannot rule out changes between captures,
prove that a file was never written, or measure how reliably a microphone
would recognize these requests. Repeated trials on the same prompts
measure these workflows on this setup. Other applications, users and
layouts need separate tests.

## One screenshot versus two on December 19, 2026

The [request summaries](eval/replays/omarchy-image-history.jsonl) cover one
pass through all ten conversations per setting at `c65fd2f`. The runs
overlapped on the same host. Each planner used Pi Durable and low reasoning.
Inputs and completion times are medians in seconds for verified completions.
The pass count includes one planned interruption per setting. The 90th
percentile uses the nearest rank. The timings exclude VM boot and speech.

| Planner | Images allowed | Clean conversations | Requests passed | First input | Completion | P90 completion | API USD recorded | Calls priced |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Go Fast | 1 | 7/10 | 24/27 | 0.83 | 2.12 | 4.24 | 0.02189 | 71/75 |
| Go Fast | 2 | 6/10 | 22/27 | 0.82 | 2.57 | 4.46 | 0.03154 | 65/71 |
| Fireworks Standard | 1 | 7/10 | 24/27 | 1.21 | 3.38 | 6.59 | 0.01133 | 70/74 |
| Fireworks Standard | 2 | 8/10 | 25/27 | 1.17 | 3.62 | 5.48 | 0.01302 | 64/66 |
| Terra | 1 | 8/10 | 25/27 | 2.09 | 5.15 | 9.50 | 0.13177 | 60/66 |
| Terra | 2 | 10/10 | 27/27 | 1.96 | 5.28 | 11.48 | 0.15937 | 60/68 |

The [rate snapshot](eval/vision_cost.py) prices reported usage across all
attempts, including failed tasks. These figures omit 30 of 420 calls with
incomplete provider counts. They are lower bounds at those rates. Billing
depends on subscriptions and discounts. The original screen-change clock
could count a delayed accessibility update, so these summaries omit that
field. First input and completion use separate timestamps.

All three planners transferred 448 from Calculator to Write with two
images. With one image, both DeepSeek routes switched back and forth until
the turn limit. Terra asked for the answer. The app switch ended the first
planner session. The earlier Calculator image supplied the missing value
when the planner restarted. Go Fast requested that view again after typing.
It also requested recall in two unsuccessful requests. No other planner
explicitly requested recall in this pass. Automatic history and explicit
recall changed together, so this comparison cannot isolate their effects.

The original grader required Escape to close the project dialog. It marked
a click on Cancel as a wrong target even when the dialog closed. These scores
retain that rule. A single pass cannot establish a reliable model ranking.

### Check after the timing fixes

At `e5389d7` we repeated the handoff, popup and redirect workflows with
two images. The [21 request summaries](eval/replays/omarchy-recovery-check.jsonl)
include the corrected first screen change. This clock uses frames whose
capture started after dispatch. A repaint alone cannot prove success.

| Planner | Passed | First input | Changed frame | Completion | Requests timed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Go Fast | 5/7 | 0.93 s | 1.75 s | 3.54 s | 4 |
| Fireworks Standard | 5/7 | 1.15 s | 1.95 s | 4.29 s | 4 |
| Terra | 7/7 | 2.84 s | 3.46 s | 6.88 s | 6 |

The medians include successful completions only. All three handled the
handoff and the planned interruption. Both DeepSeek routes sent extra
window switches after reaching the right terminal. Go Fast left a second
blocked action in the popup trace. Standard tried Return after the popup
closed, which the confirmation fixture denied.

### Preserving the planner session across app switches

At `c5fff28`, [27 live requests](eval/replays/omarchy-focus.jsonl) checked
the handoff with one and two screenshots, plus redirect and popup recovery
with one. Each combination ran once. All three routes used low reasoning.

The first request asks for 32 × 14 in Calculator. The second asks to
put “just that answer” in a new unsaved Write document. With one image,
the earlier run failed this second request on all three routes. After
the fix, all six handoffs passed. In each one the same Pi worker completed
turns 1–3 in Calculator and 4–6 across the switch to Write. The host
checked the screen after the model reported success. The table shows
elapsed seconds for the second request alone.

| Planner | Current image only | Up to two images |
| --- | ---: | ---: |
| Go Fast | 3.05 | 3.57 |
| Fireworks Standard | 3.96 | 4.41 |
| Terra | 5.03 | 5.56 |

All three redirect conversations passed. The unchanged grader passed
26 of 27 requests. In the Go Fast popup case, the first line read
`Summit` in both captures. The check for extra text below the first
line rejected the I-beam pointer. The recorded failure is retained.
These times exclude microphone processing and the runs overlapped.

## Testing session continuity and parallel work

The previous tests asked whether the right screen eventually appeared.
The redirect explicitly named the next terminal and Tandem supplied the
original window address. A new worker could pass. A warm flag measured
time since interaction. Most conversations ended after two or three
requests, and the VM had no calendar, email, Jev or helper adapters.
Serialized reads and a 24-turn reset were invisible to those checks.

The [launch film](https://youtu.be/PTuBIC_1tmc) shows why the distinction
matters. An earlier selection can compete with a corrected event name.
A map excerpt needs to reach the right draft. Multiple shader revisions
precede a recording. The [walkthrough and timing clips](https://openai.com/index/meet-skydive/)
also distinguish pointing out a control from using it, and reaction time
from complete workflow time. The following checks isolate some of those
requirements. They do not certify map cropping, draft attachments, shader
rendering, recording or live microphone latency.

### Correcting the destination without repeating the task

```sh
agent-vault-run .venv/bin/python -m tandem.eval.vm.conversations --live --planner go-fast \
  --image-history 1 --task redirect-memory --task handoff --task redirect
```

Interrupt before Calculator opens for 37 × 16. Then ask for only the
answer in a new unsaved Write document. Neither operand was on screen.
On the parent runtime at `679aa14` with the new fixture, Go Fast posted nine
wrong-target inputs and asked for the numbers after 11.67 s. At `946e2f9`
the three routes passed all 21 requests across these three workflows with
no wrong inputs. New provider runs check the worker ID on every turn.
Changing only the ID on the second request in a copy of a successful trace
caused the rescore to fail. Old traces lack this evidence.

| Planner | Corrected request | Base USD for that request |
| --- | ---: | ---: |
| Go Fast | 3.26 s | 0.001142 |
| Fireworks Standard | 3.96 s | 0.000528 |
| Terra | 6.67 s | 0.008388 |

### Independent work and long sessions

```sh
agent-vault-run .venv/bin/python -m tandem.eval.coordination --planner go-fast
agent-vault-run .venv/bin/python -m tandem.eval.coordination --planner standard --helper
.venv/bin/python -m tandem.eval.coordination --planner terra --helper
agent-vault-run .venv/bin/python -m tandem.eval.coordination --planner go-fast --long
```

The [coordination eval](eval/coordination.py) uses live planners and
synthetic calendar and email providers. Each read waits 350 ms. The first
answer must combine Creative review's time and room. A follow-up asks for
the other meeting's time without another lookup. The helper variant adds
an independent calculation. It requires a successful helper and both
named reads to overlap in the same turn. A separate test rejects a
third unrelated read followed by a late helper. All six short runs passed
at `2d86886`. Shared intervals are rounded to milliseconds.

| Planner | Two reads overlap | Three-way overlap | Two requests with helper | Base USD with helper |
| --- | ---: | ---: | ---: | ---: |
| Go Fast | 351 ms | 350 ms | 2.45 s | 0.000540 |
| Fireworks Standard | 351 ms | 350 ms | 3.71 s | 0.000256 |
| Terra | 66 ms | 266 ms | 6.33 s | 0.001908 |

The long Go Fast run inserted 24 edits to a four-panel color brief before
the follow-up. One worker handled all 27 calls, recovered the original
meeting time and used 60,522 cumulative input tokens, including 54,400
cached. This crossed the old turn limit. The separate 56,000-token
single-turn check uses a fake transport. Actual SDK compaction remains
untested at the model's context limit.

In two exploratory attempts with a saved Write frame, Go Fast read 592 both
times but skipped the requested Jev and subagent calls once. After adding a
two-line example, three further trials used both concurrently, returned 592
and posted no input. The [offline checks](../tests/test_tandem_agent.py)
cover dispatch, cancellation, prefetch denial, protected frames and costs.
The [measurement rows](eval/replays/coordination.jsonl) exclude images and
transcripts. These are small regression checks with overlapping runs and
different work per variant. They do not establish a speedup or model ranking.

### Scaling concurrency past the old four-read and two-subagent ceilings

```sh
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner go-fast --scenario reads-7
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner standard --scenario subagents-6
.venv/bin/python -m tandem.eval.concurrency --planner terra --scenario skydive-brief
```

The [concurrency benchmark](eval/concurrency.py) removes both arbitrary count
caps (`ReadBatch` and `consult`) while keeping real shared-state constraints
(one read per handle-table provider or shared browser bridge per batch, serial
desktop input, and safety checks). Each scenario runs two turns on one root
worker: a high-fan-out request followed by a follow-up or spoken redirect that
must answer from memory with zero redundant reads or subagents.

- **`reads-2/4/6/7`:** Heterogeneous synthetic app latencies (`calendar` 450 ms,
  `email` 380 ms, `executor` 340 ms, `signal` 300 ms, `t3` 240 ms, `done` 180 ms,
  `spotify` 120 ms; 2.01 s total serial I/O at `reads-7` vs 450 ms critical path).
- **`subagents-1/2/4/6`:** Independent vendor quote evaluations dispatched via
  parallel `consult` subagents, followed by disqualifying the winner on Turn 2.
- **`skydive-brief`:** Five native reads plus three parallel `consult` subagents
  in one turn, opening a simulated Write window and drafting a summary line, then
  replacing the cheapest vendor with the runner-up via `Ctrl+A` on Turn 2.
- **`--serial`:** Wraps fixture apps and helpers in a benchmark-only semaphore so
  production code stays cap-free while measuring serial wall-clock baselines.

All 36 live runs (12 scenarios × 3 planners, [concurrency.jsonl](eval/replays/concurrency.jsonl))
were factually correct on both turns with one root worker, zero Turn-2 re-reads,
and zero rate-limit or helper errors.

#### Native read fan-out (Turn 1 / total wall time, seconds)

| Planner | `reads-2` | `reads-4` | `reads-6` | `reads-7` | `reads-7` serial | `reads-7` peak / I/O saved | `reads-7` base USD |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| Go Fast | 1.73 / 2.37 s | 1.59 / 2.19 s | 1.79 / 2.32 s | 1.70 / 2.27 s | 3.20 / 3.68 s | peak 7 / 1,563 ms | $0.00112 |
| Fireworks Standard | 2.30 / 3.12 s | 2.43 / 3.29 s | 2.55 / 3.42 s | 2.52 / 3.43 s | 4.18 / 4.96 s | peak 7 / 1,564 ms | $0.00054 |
| Terra | 4.76 / 5.78 s | 4.29 / 5.93 s | 4.70 / 5.95 s | 4.91 / 6.13 s | 5.95 / 7.12 s | peak 7 / 1,564 ms | $0.00309 |

#### Subagent fan-out and combined Skydive workflow (Turn 1 / total wall time, seconds)

| Planner | `subagents-1` | `subagents-2` | `subagents-4` | `subagents-6` | `subagents-6` serial | `skydive-brief` | `skydive-brief` serial | `skydive-brief` peak / USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Go Fast | 1.80 / 2.32 s | 1.80 / 2.31 s | 2.41 / 2.81 s | 2.25 / 2.67 s | 6.00 / 6.42 s | 3.57 / 4.66 s | 10.81 / 12.16 s | peak 8 / $0.00367 |
| Fireworks Standard | 2.69 / 3.51 s | 3.20 / 4.00 s | 3.43 / 4.30 s | 4.30 / 5.98 s | 8.65 / 9.40 s | 6.38 / 8.73 s | 9.66 / 12.24 s | peak 6 / $0.00209 |
| Terra | 8.59 / 9.58 s | 7.03 / 8.53 s | 8.75 / 10.71 s | 9.84 / 11.27 s | 19.93 / 21.23 s | 9.90 / 13.08 s | 14.98 / 19.74 s | peak 4 / $0.01213 |

#### Key findings and limits

- **Read latency stays flat past four apps:** Scaling from 2 to 7 apps left total
  wall time essentially unchanged on all three planners, saving ~1.56 s of I/O
  at `reads-7` with identical token cost to serial execution.
- **Six concurrent subagents ran cleanly with 2.0–2.7× Turn-1 speedup:** Across
  all three planners, `subagents-6` finished Turn 1 in 2.25 s vs 6.00 s serial on
  Go Fast (2.67×), 4.30 s vs 8.65 s on Fireworks Standard (2.01×), and 9.84 s vs
  19.93 s on Terra (2.03×). Cost scaled linearly with subagent count because each
  `consult` spawns a fresh Pi Durable worker (`node worker.mjs`) with an uncached
  prompt prefix.
- **Token-streaming speed governs simultaneous peak concurrency:** On `skydive-brief`,
  Go Fast streamed all 8 lines quickly enough to reach `peak=8` (3.57 s vs 10.81 s
  serial, 3.03× faster on Turn 1). Terra streamed slowly enough that the fast native
  reads completed before the three `consult` lines finished streaming, capping its
  simultaneous peak at 4 (`io_saved_ms=900 ms`, failing the strict `peak >= 5`
  check even though all 8 operations ran in one turn and saved 5.08 s on Turn 1).
- **Limits:** Single trial per cell on synthetic app fixtures and a simulated
  Write surface, excluding live microphone capture and real external API rate
  limits. API USD values are base-rate estimates (Terra is subscription-billed).

### In-process Pi Durable forking and continuing from a fork

```sh
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner go-fast --scenario fork-context --helper-mode fork
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner standard --scenario fork-continue --helper-mode fork
.venv/bin/python -m tandem.eval.concurrency --planner terra --scenario subagents-6 --helper-mode fork
```

Spawning a fresh `node worker.mjs` per `consult` added ~90 ms of local boot
overhead on DeepSeek routes and ~485 ms on OpenAI Terra (plus uncached prompt
prefixes and zero conversation context). Consolidating all helper and branch
execution into the single root `worker.mjs` `Harness` via Pi Durable's native
`Conversation.fork()` takes ~1 ms per fork with zero extra Node processes,
preserves per-conversation `UsageDoc` compaction accounting, shares the parent's
system prompt and OpenAI `prompt_cache_key`, and supports `adopt_fork` to
continue the main session directly from a chosen fork.

Paired live runs across all three planners (36 rows appended to
[concurrency.jsonl](eval/replays/concurrency.jsonl)) compared `fork` (in-process
Pi Durable fork, default), `warm` (in-process isolated conversation), and `cold`
(separate Node process per helper), plus two fork-specific scenarios:

- **`fork-context`:** Turn 1 reads Calendar, Email, Done, and T3; Turn 2 asks
  two parallel `consult` subagents about those earlier facts without repeating
  them in the question text.
- **`fork-continue`:** Runs Turn 1 on the root conversation (`ORBIT-42`,
  `$2,600` budget cap), forks two speculative vendor-evaluation branches
  concurrently, calls `adopt()` on the winning branch (`DECISION-BETA-77`,
  `$2,543`), releases the rejected sibling branch (`REJECTED-GAMMA-99`, `$2,790`),
  and continues with normal `stream_turn()` on the adopted fork.

#### Helper mode comparison (Turn 1 / total wall time, median `helper_ms`, cache ratio, base USD)

| Planner | Scenario | `cold` (new Node) | `warm` (in-process isolated) | `fork` (in-process Pi Durable fork) |
| --- | --- | --- | --- | --- |
| Go Fast | `subagents-6` | 2.71 / 3.21 s · 804 ms · 65% · $0.00187 | 2.25 / 2.86 s · 666 ms · 61% · $0.00228 | 2.56 / 3.02 s · **652 ms** · **82%** · $0.00230 |
| Go Fast | `skydive-brief` | 5.21 / 6.50 s · 787 ms · 81% · $0.00401 | 4.00 / 5.32 s · 1,194 ms · 79% · $0.00323 | **3.10** / 5.63 s · **533 ms** · 75% · $0.00368 |
| Fireworks Standard | `subagents-6` | 4.08 / 5.29 s · 1,048 ms · 64% · $0.00109 | 4.31 / 5.23 s · 823 ms · 46% · $0.00106 | **3.77 / 4.55 s** · 964 ms · **79%** · $0.00116 |
| Fireworks Standard | `skydive-brief` | 6.26 / 8.43 s · 1,367 ms · 76% · $0.00147 | 5.72 / 8.53 s · 831 ms · 76% · $0.00146 | 6.47 / 8.73 s · **926 ms** · **82%** · $0.00148 |
| Terra | `subagents-6` | 11.99 / 13.23 s · 2,248 ms · 33% · $0.00554 | 10.28 / 12.39 s · 1,588 ms · 33% · $0.00538 | **8.71 / 10.54 s** · **1,219 ms** · **54%** · $0.00699 |
| Terra | `skydive-brief` | 11.07 / 14.77 s · 2,391 ms · 67% · $0.00824 | 10.30 / 13.91 s · 1,628 ms · 51% · $0.01091 | **9.29 / 12.70 s** · **1,372 ms** · 31% · $0.01821 |

#### Context inheritance (`fork-context`) and speculative continuation (`fork-continue`)

| Planner | `fork-context` (`warm` isolated) | `fork-context` (`fork`) | `fork-continue` (speculative branch + `adopt`) |
| --- | --- | --- | --- |
| Go Fast | **Failed** (0/4 facts) · 3.78 s · $0.00156 | **Passed (4/4)** · **3.29 s** · 78% cached · **$0.00124** | **Passed** · `adopt` 1 ms · overlap 583 ms · 1.98 s · no leak · $0.00062 |
| Fireworks Standard | Retried 6 helpers · 10.10 s · $0.00130 | **Passed (2 helpers)** · **5.32 s** · 79% cached · **$0.00065** | **Passed** · `adopt` 1 ms · overlap 1,153 ms · 3.16 s · no leak · $0.00035 |
| Terra | 16.47 s · helper med 3,794 ms · $0.00357 | **Passed (2 helpers)** · **11.16 s** · helper med **1,322 ms** · 61% cached · $0.00552 | **Passed** · `adopt` 1 ms · overlap 1,978 ms · 11.35 s · no leak · $0.00135 |

#### Key findings

- **Every `fork` and `fork-continue` run passed (15/15 across all three planners).**
- **Eliminating cold Node boots cut Terra helper latency in half:** Median
  `helper_ms` on Terra dropped from 2,248–2,391 ms (`cold`) to 1,219–1,372 ms
  (`fork`), cutting `subagents-6` Turn 1 by 3.28 s and `skydive-brief` Turn 1 by
  1.78 s.
- **Inherited context makes subagents faster and cheaper when questions reference
  the conversation:** On `fork-context`, stateless `warm` helpers failed outright
  on Go Fast (0/4 facts) and forced Fireworks Standard into 6 retry helpers
  (1.90× slower, 2.0× cost), while `fork` passed cleanly in 2 helpers on all
  three routes.
- **Continuing from a fork takes ~1 ms with zero branch leakage:** On
  `fork-continue`, all three planners ran both speculative branches concurrently,
  promoted the winning branch in 1 ms on the same worker, recalled both pre-fork
  and winning-branch facts on the next `stream_turn()`, and never leaked the
  rejected sibling branch.
- **Honest cost trade-off on Turn-1 visual forks with Terra:** When `skydive-brief`
  forks mid-stream on Turn 1 *before* OpenAI has finished caching the first
  visual prompt, the three concurrent forks can miss OpenAI's cache and increase
  input token spend ($0.0182 vs $0.0109 `warm` on Terra). On DeepSeek routes
  (Go Fast and Fireworks Standard), `fork` hit 75–82% cache and matched
  isolated helper cost. Callers that need stateless zero-context analysis on
  expensive visual Turn-1 prompts can pass `helper_mode="warm"` (still in-process
  with 0 ms boot).

### Unlimited image history, non-blocking background compaction, and speculative open branching

```sh
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner go-fast --scenario visual-history --image-history all
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner standard --scenario bg-compaction
.venv/bin/python -m tandem.eval.concurrency --planner terra --scenario speculative-open --speculative
agent-vault-run .venv/bin/python -m tandem.eval.concurrency --planner go-fast --scenario jev-branch-pick
```

Three follow-up architectural changes were implemented and measured live across
all three planners (16 rows appended to [concurrency.jsonl](eval/replays/concurrency.jsonl)):

1. **Unlimited image history (`image_history=None` / `--image-history all`):**
   Evicting image `N-2` on Turn `N` mutates an earlier user message in the
   prefix, invalidating the provider's prompt cache on every turn from Turn 3
   onward. Keeping every screenshot in the append-only conversation (and
   eliding duplicate uploads with `hasFrame: true` when a frame is unchanged)
   preserves prefix caching until Pi Durable's compaction summarizes older
   turns and drops their images automatically.
2. **Non-blocking background compaction in Pi Durable:** Removed
   `backgroundTokens: 0` from [worker.mjs](../durable/worker.mjs) so Pi Durable
   runs its built-in background compaction policy (`reserveTokens=16384`,
   `keepRecentTokens=20000`, `backgroundTokens=32768`; configurable context
   windows: `272,000` on Terra, `131,072` on Go/Fireworks) while active turns
   keep streaming without pausing.
3. **Speculative open branching in `ContinuousLoop` (`tandem/speculative.py`):**
   When `speculative_branching=True` and `open "App"` executes with a pending
   window launch, Tandem starts a `DurablePlanner.branch()` concurrently with
   `wait_for_change()`. A deterministic ~0 ms window matcher adopts the winning
   fork (~1 ms) when the expected window opens without a blocking dialog, or
   discards the fork immediately on popup/mismatch without polluting the root
   session.

#### Visual history: `--image-history 2` vs `--image-history all` (6 turns, 5 distinct screens + 1 unchanged frame)

| Planner | `images-2` (Turns 3–6 cache · recall · wall · base USD) | `images-all` (Turns 3–6 cache · recall · wall · base USD) | Delta |
| --- | --- | --- | --- |
| Go Fast | 0.0% · 0/4 (fail) · 3.63 s · $0.00150 | **72.4%** · **4/4 (pass)** · **3.36 s** · **$0.00088** | **-41% cost, -7% time** |
| Fireworks Standard | 0.0% · 0/4 (fail) · 6.52 s · $0.00081 | **58.1%** · **4/4 (pass)** · **6.21 s** · **$0.00054** | **-34% cost, -5% time** |
| Terra | 0.0% · 1/4 (fail) · 11.24 s · $0.00375 | **49.5%** (97% T5, 79% T6) · **4/4 (pass)** · **9.48 s** · **$0.00355** | **-5% cost, -16% time** |

#### Non-blocking background compaction (`bg-compaction`) and speculative open (`speculative-open`, 600 ms Write launch)

| Planner | `bg-compaction` (6 turns) | `speculative-open` baseline (T1 / wall / USD) | `speculative-open` speculative (T1 / wall / USD) |
| --- | --- | --- | --- |
| Go Fast | **Pass (3/3 facts)** · bg on T2, T3 ran 446 ms unblocked, compacted T4 · 2.99 s | 2.32 s / 3.77 s · $0.00094 | **1.90 s / 3.16 s (-611 ms)** · overlap 602 ms, adopt 1 ms · $0.00104 |
| Fireworks Standard | **Pass (3/3 facts)** · 2 bg compactions, images 3→2, zero stall · 6.24 s | 4.76 s / 7.07 s · $0.00071 | **3.51 s / 5.11 s (-1.96 s)** · overlap 601 ms, adopt 2 ms · **$0.00037 (-48%)** |
| Terra | **Pass (3/3 facts)** · bg on T2, T3 ran 1.60 s unblocked, compacted T4 (98% T6 cache) · 11.12 s | 5.94 s / 9.13 s · $0.00306 | **4.50 s / 7.84 s (-1.29 s)** · overlap 602 ms, adopt 1 ms · $0.00409 |

#### Branch selection: deterministic code vs Jev 1.16 visual choice (`jev-branch-pick`)

- **Deterministic window matching (`matches_opened_target`):** **0 ms**, **$0**,
  exact whenever Hyprland window class/title or accessibility metadata
  distinguishes the outcome (app opens, focus switches, dialogs).
- **Jev 1.16 (`typesafe/jev-1.16` on OpenRouter with 640×320 JPEG frames):**
  **3/3 accurate** (`write_ready`, `popup_blocking`, `wrong_app`), **195–204 ms
  warm** (414 ms cold), **$0.000059 total (~$0.00002/call)**. Use deterministic
  code whenever window metadata settles the branch; reserve Jev for ambiguous
  same-window visual outcomes where ~200 ms still beats a full planner replan.

### Full QEMU VM verification with default unlimited image history and background compaction

After flipping `DEFAULT_IMAGE_HISTORY = None` (`all`) and
`ContinuousLoop(..., speculative_branching=True)` to be the defaults, all 11
QEMU VM conversation workflows (29 live requests per planner, 87 requests total)
were run end-to-end across Go Fast, Fireworks Standard, and Terra (87 sanitized
rows appended to [omarchy-image-history.jsonl](eval/replays/omarchy-image-history.jsonl)).

| Planner | Old `--image-history 2` (10 workflows, 27 reqs) | New default `--image-history all` (11 workflows, 29 reqs) | Delta |
| --- | --- | --- | --- |
| Go Fast | 22/27 pass · 2.57 s med · 42.2% cache · $0.03154 | **27/29 pass (29/29 goals)** · **2.04 s** med · **79.0% cache** · **$0.01670** | **+36.8 pts cache, -21% med time, -47% cost** |
| Fireworks Standard | 25/27 pass · 3.62 s med · 53.2% cache · $0.01302 | **28/29 pass (29/29 goals)** · **3.47 s** med · **75.7% cache** · **$0.00965** | **+22.5 pts cache, -4% med time, -26% cost** |
| Terra | 27/27 pass · 5.28 s med · 4.7% cache · $0.15937 | **29/29 pass (11/11 clean)** · **4.91 s** med · **78.0% cache** · **$0.07074** | **+73.3 pts cache, -7% med time, -56% cost** |

- **87/87 real Omarchy desktop goals achieved (`goal: True`)** across all three
  planners, with zero wrong-target regressions from unlimited image retention.
- **Miss details:** On Go Fast and Fireworks Standard, `dialog` request 3
  clicked Zenity's Cancel button and closed the dialog cleanly (`goal: True`),
  which trips the grader rule expecting `press escape`. On Go Fast,
  `redirect-memory` request 2 recalled `37 × 16 = 592` across the interruption
  and typed `592` into Write (`goal: True`), but emitted `done` on the same tick
  before the first `omawrite` repaint (`false_completion`). Terra passed all
  11/11 workflows (29/29 requests) with zero wrong targets and zero false
  completions.
- **Scope note:** The QEMU guest proxy (`StreamingGuestPlanner`) relays
  `stream_turn` lines over virtio-serial and does not implement `.branch()`, so
  these VM runs verify unlimited image history and background compaction
  end-to-end on real apps; speculative open branching is verified in offline
  `ContinuousLoop` regressions and live `speculative-open` runs above.
