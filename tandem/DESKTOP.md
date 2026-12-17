# Milestone 2 · Live desktop actions on Omarchy

See the [multi-step workflows](WORKFLOWS.md) for the follow-up on verified sequences.

**Follow-up.** Both low-effort planners predicted all 14 recorded changes
using [measurable app properties](#checking-app-properties). We executed eight
of those plans per model again and confirmed all 16 changes on the desktop.

## Original live experiment

On December 17, 2026, we ran [17 one-step tasks](eval/replays/desktop.json)
per planner on an Omarchy desktop. Fourteen tasks call for an action.
Three call for no input. We requested low effort explicitly from both
[subscription planners](PLANNERS.md).

### Results

| Low effort | Correct changes | Also matched the prediction | Correct stops | Median total | Median read after input |
| --- | ---: | ---: | ---: | ---: | ---: |
| DeepSeek V4.1 Flash via OpenCode Go | 13/14 | 11/14 | 3/3 | 3.89 s | 247 ms |
| GPT-6.1 Terra via Codex | 14/14 | 11/14 | 3/3 | 2.90 s | 248 ms |

The times cover the same 13 actions both models executed. Total time starts
with a live observation and includes planning, rechecking, dispatch and the
final read. It excludes client startup, test setup and cleanup. Median planning
took 3.28 s for DeepSeek and 1.99 s for Terra. The slowest DeepSeek call took
18.39 s. Each model saw each task once. This sample cannot establish a speed
or accuracy ranking.

DeepSeek deferred thread search. The observation “no thread search” could
mean closed or unavailable. Its other two misses were “Archive” for “Archived”
and “Log Out” for “Logout”. Terra predicted “current thread search” and “Audio
panel” where the checker accepted “thread search” and “Audio”. It also
predicted “Shutdown”, a real item on System that our sensor omitted. The
strict score retains those misses. All five actions reached their intended
state. None of the power options were activated.

A separate [live fault check](eval/replays/desktop-faults.jsonl) used a fixed
plan to open Appearance. Returning to the root menu or opening System failed
verification. Closing the menu during planning prevented dispatch. The
correct submenu passed. Four checks on one menu tell us little about rare
false confirmations across apps.

## How the run worked

1. An app-specific probe read the current state. The planner received that
   short description, the task, the existing action vocabulary and the format
   of the reading to predict. It received no answer key or list of outcomes.
2. The client checked the starting state again after planning. A changed
   observation stopped the step. Only implemented actions could run.
3. A lab client exposed the selected action as a named button to Freefall's
   WireGate and WireSink. It used a KillSwitch with process signals and a stop
   file. The client delivered the approved press through an app adapter.
   The synthetic button has no useful geometry. This tests named dispatch.
   It does not validate Freefall's native Wayland keyboard path or global Esc.
4. The sensor read the app again. The [replay](eval/live_desktop.py) checks
   the action and changed state against the task, then separately compares
   the prediction with the sensor's accepted readings. Matching ignores case
   and surrounding whitespace. Acknowledgement alone earns no credit.

The run used the same short action lists as the earlier benchmark. The
planner saw a summary from each probe, never the full screen or a complete
live control list. Some probes recognize just one positive state. The log
records their decisions and cannot independently recheck raw pixels.
The negative requests used no enabled actions in the client. Both planners
voluntarily deferred all three before dispatch.

The [run log](eval/replays/desktop-live.jsonl) contains the planner's answer,
the available observations and timings. We scored the predictions from the saved
readings, then moved the same check into the live runner and repeated the
fault check. Replay it offline from the repository root.

```sh
.venv/bin/python -m tandem.eval.live_desktop
```

## What counted as evidence

| Surface | Independent observation |
| --- | --- |
| T3 Code | The thread find box said “Find in thread”. The terminal showed its prompt and the same remote shell process and terminal device survived the toggle. |
| Google Messages | The signed-in conversation list changed to a menu showing Archived and Spam & blocked, or to the new conversation route with a visible recipient input. No recipients, text or sends. |
| Google Calendar | The date in the page title and the day-view route agreed, including the shorter route for today. The date advanced from December 16 to 17 and returned. No event edits. |
| Chromium | In a disposable profile the window title and address bar identified History or Downloads. The original test tab remained visible and selectable. |
| Omarchy menu | Image text from the open menu had to include all three identifying labels for Appearance or System. The test opened each submenu and stopped there. |
| Apps | Xournal++ launched from a filtered app grid. Hyprland identified the focused window. For Nightly we matched the existing window by class and initial title and verified its address after focus. |
| Quickshell | The audio panel showed both INPUT and OUTPUT with the same default devices. Notification replay added six cards and a recent title appeared on screen. Original live alerts and the six recent history entries survived. |

## What went wrong during setup

The first pass collected plans with suggested outcomes, then dispatched them
separately. It exposed several problems with the adapters.

- T3's Ctrl+F missed after a header click. Focusing the conversation first
  fixed it. We opened an empty terminal for setup and closed only that
  terminal afterward.
- The grid called the installed Nightly build “T3 Code”. Six launches closed
  the grid, but only one focused the window within four seconds. Targeting
  the existing window directly worked six times out of six, in about 30 ms
  from dispatch through verification. These trials reused saved plans.
- Chromium replaced a blank tab when opening Downloads. A real local page
  made preserving the current tab testable.
- Calendar omits today's date from its URL. Messages can expose controls
  while a loading overlay still blocks input. Menu icons confused text
  recognition. We checked the date in the title, waited for the overlay
  to clear and cropped the menu to its text column.
- Quickshell prunes entries older than 24 hours when reading history.
  The first check saw 35 entries become 33. We then checked the six replayed
  entries and the pre-existing active alerts, and removed only the extra
  persistent replay card after the others expired.


## Checking app properties

The old check asked the planner to guess the words a sensor would report.
For example, “current thread search” failed a check for “thread search”.
The [new prompt](eval/state.py) says the search box is closed and gives the
planner the scopes the app can distinguish. A planner can now respond with
`["Find in current thread", {"search_scope": "thread"}]`. The live probe
looks for “Find in thread” in T3. A terminal search, an unchanged screen
or an unreadable result cannot confirm the prediction.

The [runner](eval/live_desktop.py) requires one measurable change, rechecks
the starting observation before dispatch and compares the predicted property
with fresh evidence. The evaluation separately checks the requested action
and target. A planner can accurately predict the wrong submenu and still
fail the task. Dry run remains the default.

### Results with the new prompt

- **Recorded desktop states.** Each planner made [17 new low-effort plans](eval/replays/state-plans.jsonl)
  using the same recorded starting states. Both matched the action and
  result on 14/14 and deferred on 3/3. The replay uses an earlier observation
  of the chosen action, including Terra's original thread search for both models.
- **Fresh desktop checks.** We [executed eight saved plans per model](eval/replays/state-live.jsonl)
  with a new read before and after each action. All 16 passed. We checked
  T3 thread search, both Messages views, both Calendar directions, both
  Omarchy submenus and Quickshell audio. T3 already had conversation focus.
  We did not repeat the terminal and browser setup or include planning time.
  Chromium, app focus, notification history and terminal visibility were replay only.
- **False confirmations.** [Tests](../tests/test_tandem_state.py) substituted
  the starting state, an unknown reading and every other recorded result
  for each prediction. None of 416 substitutions passed. Many belong to
  unrelated apps and both models often predicted the same change. These are
  regression checks, not 416 independent trials. We also checked wrong
  outcomes within each app, including the stable build of T3 in place of
  Nightly, and replayed the live menu faults.

### Did medium effort recover T3 search?

In [20 DeepSeek calls](eval/replays/search-effort.jsonl) we alternated
which effort ran first in each pair. We ran the original prompt first,
then repeated with the new prompt.

| Requested effort | Original correct action | Original also verified | New correct action | New also verified |
| --- | ---: | ---: | ---: | ---: |
| Low | 3/5 | 0/5 | 5/5 | 5/5 |
| Medium | 3/5 | 0/5 | 5/5 | 5/5 |

All six original correct choices used “current thread search”. The other
four calls deferred. Go accepted `medium`. [DeepSeek's API reference](https://api-docs.deepseek.com/api/create-chat-completion/)
maps it to `high` for compatibility. Go did not attest to the effective
budget. We saw no benefit from requesting medium on this task.

The new prompt changes both the starting description and the answer format.
It exposes app-specific categories, including possible search scopes, without
showing the task's expected result. This small repeat on known tasks cannot
tell us which change helped or how well either planner will generalize.
The next useful test is a new workflow where the same control can produce
different results, such as opening a new terminal instead of restoring the
existing one. The sensor must be able to tell which happened.

### Reproduce offline

```sh
.venv/bin/python -m tandem.eval.state_study --model deepseek-v4.1-flash
.venv/bin/python -m tandem.eval.state_study --model gpt-6.1-terra
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_state.py
```

Add `--collect NEW_FILE` to a planner command to request new low-effort
plans through the corresponding subscription. DeepSeek collection uses
`agent-vault-run` before the command. Collection sends no desktop input.

The original desktop-specific scripts are lab material under
`~/.local/state/tandem/live/online` and the follow-up scripts are under
`~/.local/state/tandem/state-study` on desktop. They depend on that session's
window layout, app versions, terminal identity and installed tools.
The repository contains the portable runner, tests and offline replay.
