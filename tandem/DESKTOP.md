# Milestone 2 · Live desktop actions on Omarchy

On December 17, 2026, we ran [17 one-step tasks](eval/replays/desktop.json)
per planner on an Omarchy desktop. Fourteen tasks call for an action.
Three call for no input. We requested low effort explicitly from both
[subscription planners](PLANNERS.md).

## Results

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


## Next test

Let the planner specify a property of the app, such as the focused window,
search scope or calendar date. Have the client report that property before
and after the press. Keep the independent task check and add wrong-state
trials for each app. This would distinguish an unavailable control from a
closed panel and avoid rejecting correct actions over spelling differences.

The desktop-specific scripts are lab material under
`~/.local/state/tandem/live/online` on desktop. They depend on that session's
window layout, app versions, terminal identity and installed tools. They
are not a general-purpose driver. The repository contains the portable
runner, tests and offline replay.
