# Milestone 2 · Subscription planners at low effort

## Development defaults

The voice listener starts in local dry run. Select `--planner go` for
Go Fast or `--planner fireworks` for Fireworks Standard. Both use Agent Vault.
Use `--no-go-fast` or `--fireworks-tier ultrafast` to select the other speeds.
The DeepSeek request specifies low reasoning and leaves the output limit
to the provider. The timeout, safety gate and stop controls still apply.

## Historical Fireworks Nexus Ultra-fast results

The December 19, 2026 run used the Ultra-fast router through Agent Vault.
Each row measures a planner response, excluding speech, capture and execution.
No desktop input was sent. The first two sets cover the same 17 tasks in
different formats. The streaming run repeats the first set with a pooled HTTP
client and a short system instruction to return JSON.

| Planning task | Correct | Median |
| --- | ---: | ---: |
| [Choose action and outcome](eval/replays/desktop-answers.jsonl) | 17/17 | 553 ms |
| [Predict changed properties](eval/replays/state-plans.jsonl) | 17/17 | 542 ms |
| [Stream action and outcome](eval/replays/fireworks-stream.jsonl) | 17/17 | 520 ms |
| [Match successful workflow steps](eval/replays/fireworks-workflows.jsonl) | 5/5 | 701 ms |
| [Match document plans](eval/replays/fireworks-documents.jsonl) | 7/7 | 544 ms |
| [Recover from a recorded detour](eval/replays/fireworks-recovery.jsonl) | 3/4 | 1,176 ms |

All three desktop runs included three correct deferrals. The saved low-effort
Go and Terra runs also scored 17/17 on the first row, with medians of 2,843
and 1,764 ms. They ran on a different day. These small samples measure the
complete provider routes and cannot isolate model speed.

The first streaming pass returned an empty answer for `messages-missing` at
the loop's 400-token cap. Reasoning shares that budget. The reported rerun
used a 4,096-token minimum for Fireworks. For document plans, the abbreviated
verification readings in `low.jsonl` omit buttons. Using those alone matched
only one plan. The reported run used `plan_prompt` with the full initial
control lists from `xournal-read-0` and `papers-search-0` in
[app_frames.jsonl](eval/replays/app_frames.jsonl) and the goals in `low.jsonl`.
Recovery used `recovery_prompt` on the first saved detour per task. On
`archive-return` the model chose “Messages” instead of “Done” to exit the archive.

Score the saved results offline from the repository root.

```sh
model=deepseek-v4p1-flash-1214-ultrafast
.venv/bin/python -m tandem.eval.desktop --model "$model" --effort low
.venv/bin/python -m tandem.eval.state_study --model "$model"
.venv/bin/python -m tandem.eval.workflows --model "$model"
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_fireworks.py
```

For new calls, use a bearer key scoped to `api.fireworks.ai/inference/v1/*`
through Agent Vault or set `FIREWORKS_NEXUS_API_KEY` for direct evals and
omit the launcher prefix. These commands consume quota and require new files.

```sh
agent-vault-run .venv/bin/python -m tandem.eval.desktop --model "$model" --effort low --collect desktop.jsonl
agent-vault-run .venv/bin/python -m tandem.eval.state_study --model "$model" --collect states.jsonl
agent-vault-run .venv/bin/python -m tandem.eval.workflows --model "$model" --collect workflows.jsonl
agent-vault-run .venv/bin/python -m tandem.eval.streaming --collect stream.jsonl
```

## Earlier subscription comparison

DeepSeek V4.1 Flash through OpenCode Go is the default for the new planner
evaluation. On December 16 the [Go catalog](https://opencode.ai/inference/go/openai/v1/models)
mapped `deepseek-v4.1-flash` to `deepseek/deepseek-v4.1-flash-1214`. That alias
can change. The comparison used `gpt-6.1-terra` through a signed-in ChatGPT
Codex client. Freefall's normal configuration and earlier benchmark records
still refer to Gemini. Neither experiment falls back to Gemini.

Both models received the same task prompts. The [adapter](eval/planner.py)
requires an explicit effort. Go gets `reasoning_effort` with each request through
Agent Vault. In this historical run Terra received `effort` on each Codex turn in a fresh ephemeral thread
with the Freefall command tool removed. The client process stays warm.
[Offline tests](../tests/test_tandem_planner.py) inspect the outgoing requests.
We measured the requested setting. Neither service independently attested
to the internal reasoning budget.

## Live results

One run of each of the [seven workflows](SESSIONS.md) per model on the same
Omarchy desktop, with separate X11 displays, generated documents and temporary
profiles. Each task had one persistent Freefall session. Both models received
the same controls, goals and app-specific hints. The session timer includes
the initial planner request and every press through confirmation. It excludes
app and client startup. The two runs overlapped. Go opened a fresh proxied HTTP
client per request. These times measure the complete routes used here.

| Low effort | Tasks completed | Verified steps | Median initial plan | Median verified step | Median whole task |
| --- | ---: | ---: | ---: | ---: | ---: |
| DeepSeek 1214 | 7/7 | 17/17 | 3.19 s | 518 ms | 4.67 s |
| Terra | 7/7 | 17/17 | 1.89 s | 542 ms | 3.90 s |

The [observations](eval/replays/low.jsonl) include the planned result and two
sources of evidence for each step. The replay tests also check each intermediate
page, zoom and panel against the task independently of the proposed plan.
Both planners toggled Search twice with no repair call.

An earlier prompt asked for a newly visible label. Terra low described each
panel change in a sentence on both Papers tasks. The verifier expects a literal
label. We asked both models for just the exact label before running the live
comparison. The earlier planning-only sweep used that old prompt, included
higher effort levels, and stopped partway through DeepSeek. One max-effort
recovery request timed out after 40 seconds. Those calls are excluded from
the low-effort results. This study cannot rank effort levels or establish a
reliability difference.

## Additional desktop tasks

Both planners chose the intended action and state in all 14 answerable cases.
Both declined all three requests that were ambiguous or impossible in one
step. Median response times across the 17 prompts were 2.84 seconds for
DeepSeek and 1.76 seconds for Terra.

The [tasks](eval/replays/desktop.json) use short, curated lists of actions and
possible outcomes. The [responses](eval/replays/desktop-answers.jsonl) test
planning only. The action labels came from these sources.

- T3 Code's installed client including thread, browser and terminal search.
- Signed-in Google Messages and Calendar in Chromium. Opening the Messages
  menu exposed Archived and Spam & blocked. Calendar advanced from December
  16 to 17 and returned to 16. The tests use visible controls and dates.
  The archive itself was not verified. No messages were sent or events edited.
- The local Chromium keybinding list, Omarchy root menu and installed app
  launchers, including both T3 builds.
- Running Hyprland bindings and the installed Quickshell audio panel and
  notification history definitions.

These scores cover planning only. The [live follow-up](DESKTOP.md) ran
the actions, checked fresh app state and asked both planners to predict the
outcome without a list of answers. The Apps grid showed one T3 Code entry,
which ran Nightly. The two names in the planning vocabulary overstated the
choices available in the grid.

## Repeat

From the repository root, score saved responses and replay live outcomes offline.

```sh
.venv/bin/python -m tandem.eval.desktop --effort low
.venv/bin/python -m tandem.eval.desktop --model gpt-6.1-terra --effort low
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem*.py
```

For fresh planning-only calls, choose new output paths. These commands use
the subscriptions and send no desktop input. Keep the proxies separate.

```sh
agent-vault-run .venv/bin/python -m tandem.eval.desktop --effort low --collect /tmp/go-low.jsonl
.venv/bin/python -m tandem.eval.desktop --model gpt-6.1-terra --effort low --collect /tmp/terra-low.jsonl
```

## Comparing planner inputs

The original Terra desktop eval used Codex app-server. Its reported input included
session context beyond the task prompt. New desktop, VM and continuous voice runs default to Pi. Use `--terra-transport codex` in continuous voice mode to select the earlier transport. To measure the same desktop cases
through Pi with the OpenAI subscription, sign in to Pi and run the following
outside the API proxy. This starts a fresh Pi Durable session per case, with
low thinking and no tools or project context files.

```sh
.venv/bin/python -m tandem.eval.streaming --planner pi-terra --collect pi-terra.jsonl
```

For visual control, Pi Durable sends up to two images per request.
Use `--image-history 0` for text only.

Control lists have three forms. `FULL` replaces the list, even when empty.
`DIFF` contains `+ #N ...` to add or replace and `- #N` to remove.
`UNCHANGED` retains the previous list. A new window or thread gets a full
list. The stateless adapter resets at 12 turns so an edit never depends
on a discarded baseline. A full list is also used when shorter than a diff.

Desktop eval rows include `usage`. Voice traces include per-turn counts,
Jev requests, and totals for the utterance. Read local files with
`scripts/tandem usage path/to/voice-*.jsonl` or pipe JSONL into
`scripts/tandem usage`. The report omits transcripts. A question mark means
the provider did not report a count. A trailing plus marks a partial sum.
Cached input is part of input and reasoning is part of output. Do not add
these subsets again. Interrupted requests can lack final usage.

## Omarchy vision replay before Pi Durable

Each route got the same 15 screenshots from an isolated VM, twice.
Each pass asks for 15 visual readings and seven click coordinates.
The [runner](eval/vision.py) checks the visible label or whether the point
falls inside the requested control. Each sequence starts a new session.
The next frame is fixed even on a miss. No clicks are executed. This tests
perception and targeting, not end-to-end task completion.

Run Terra outside the proxy. The other routes use Agent Vault. All request low reasoning.

```sh
.venv/bin/python -m tandem.eval.vision pi pi.jsonl --repeat 2
for route in go go-fast standard flex ultrafast; do
    agent-vault-run .venv/bin/python -m tandem.eval.vision "$route" "$route.jsonl" --repeat 2
done
```

The pilot hit the 400-token limit before some DeepSeek replies. The runs
below reserve 4,096 output tokens including reasoning.

Latency includes session startup and completion of the streamed answer.
The routes ran concurrently. The 95th percentile uses nearest rank.
Token totals include cached input and reasoning where reported.
Pi reuses earlier images and sent 36 frames. DeepSeek received 44 frames
and retained only text history. Pi did not report a reasoning breakdown.

| Completed run | Correct | Median ms | P95 ms | Input | Cached | Output |
|---|---:|---:|---:|---:|---:|---:|
| go-fast | 44 / 44 | 621.0 | 1309 | 23390 | 7296 | 7494 |
| ultrafast | 44 / 44 | 628.5 | 836 | 23390 | 2626 | 5928 |
| standard | 44 / 44 | 1123.0 | 1728 | 23390 | 2840 | 5905 |
| pi | 44 / 44 | 1439.5 | 2127 | 92794 | 54360 | 248 |
| go | 44 / 44 | 1439.5 | 5418 | 23390 | 7680 | 9789 |
| flex | 44 / 44 | 1712.5 | 4183 | 23390 | 2370 | 7872 |

[Completed runs](eval/replays/vision/results.jsonl) include a full Flex retry.
The [first Flex attempt](eval/replays/vision/flex-partial.jsonl) missed the
Screensaver row and timed out on request 18 after 16 correct responses.


## Pi Durable vision replay

Install with `npm ci --prefix tandem/durable` on Node 24 or newer.
The continuous Terra, Go and Fireworks planners, desktop collector, VM
comparison and vision replay use Pi Durable with in-memory storage.
The generic `--planner pi` still selects Pi CLI RPC. The explicit Codex
transport and legacy loop keep their own context rules.

`--image-history N` caps the number of images in the outgoing request,
including the latest. It preserves earlier text. Zero disables planner images.
The default is two for continuous Terra, Go and Fireworks and for the
vision replay. Text-only studies explicitly use zero. Missing and password-marked
current frames suppress every image on that turn. In-memory history lasts
until the session is discarded. The count does not control separate Jev calls.

The [December 19 run](eval/replays/vision/durable.jsonl) used one image per
turn and low reasoning. The worker counted images after provider conversion.
All 125 completed requests contained exactly one image. The six routes ran
concurrently. Times include worker startup at each sequence boundary.
Flex timed out after 45 seconds at the first click target and again on retry.
Its rows cover only the reading tasks. No cost is assigned to failed calls.

| Route | Correct | Median ms | Base USD for completed requests |
|---|---:|---:|---:|
| Go Fast | 22/22 | 626.5 | 0.00796 |
| Fireworks Ultra-fast | 21/22 | 698 | 0.01198 |
| Fireworks Standard | 22/22 | 1123 | 0.00434 |
| Terra | 22/22 | 1445.5 | 0.019925 |
| Go | 21/22 | 2112.5 | 0.00376 |
| Fireworks Flex | 15/15 read only | 1718 | 0.00160 |

Recalculate with `python -m tandem.eval.vision_cost tandem/eval/replays/vision/durable.jsonl`.
The [rate snapshot](eval/vision_cost.py) uses [Fireworks pricing](https://fireworks.ai/pricing)
and the [Go catalog](https://opencode.ai/inference/go/openai/v1/models).
These are metered equivalents before subscription allowances, time multipliers
and discounts. Cached tokens replace regular input in the calculation.
Reasoning already counts toward output. Terra uses [standard API rates](https://developers.openai.com/api/docs/models/gpt-6.1-terra)
as an estimate for comparison. Subscription billing is separate. The saved
usage does not distinguish cache writes, so any are counted as regular input.

### Two-image development run

[All 66 requests](eval/replays/vision/two-images.jsonl) used the new defaults.
Each route began five sequences with one image and sent two images on the
remaining 17 turns. The fixtures test reading and click coordinates. They
do not measure whether the planner recovered after taking a wrong action.

| Route | Correct | Median ms | Input | Output | Estimated API USD |
|---|---:|---:|---:|---:|---:|
| Go Fast | 22/22 | 785 | 18,950 | 3,066 | 0.00891 |
| Fireworks Standard | 22/22 | 1,238.5 | 18,950 | 3,076 | 0.00454 |
| Terra | 22/22 | 1,484 | 32,378 | 124 | 0.03300 |

The one-image run also passed all 22 checks on these three routes.
Both image history and the DeepSeek output allowance changed between runs.
Use `python -m tandem.eval.vision_cost tandem/eval/replays/vision/two-images.jsonl`
to recalculate estimates.
