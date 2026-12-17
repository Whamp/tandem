# Milestone 2 · Subscription planners at low effort

DeepSeek V4.1 Flash through OpenCode Go is the default for the new planner
evaluation. On December 16 the [Go catalog](https://opencode.ai/inference/go/openai/v1/models)
mapped `deepseek-v4.1-flash` to `deepseek/deepseek-v4.1-flash-1214`. That alias
can change. The comparison used `gpt-6.1-terra` through a signed-in ChatGPT
Codex client. Freefall's normal configuration and earlier benchmark records
still refer to Gemini. Neither experiment falls back to Gemini.

Both models received the same task prompts. The [adapter](eval/planner.py)
requires an explicit effort. Go gets `reasoning_effort` with each request through
Agent Vault. Terra gets `effort` on each Codex turn in a fresh ephemeral thread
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

The two real Google observations informed the tasks. The models did not
drive those apps. The choices make this a relatively easy check. Next, give
the planner the actual pre-action screen without suggested outcomes and
verify its prediction against a fresh observation. Account for stale screens,
wrong panels, focus changes and actions that have no effect.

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
