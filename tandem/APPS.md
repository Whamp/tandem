# Milestone 1 · Real application workflows

**Keep the picker outside Freefall.** On 18 recorded workflows, adding
Jev 1.16 to exact matching completed no extra tasks when Gemini named the
buttons. In the two places where exact matching needed help, Jev declined
both times. This held across five runs. The strongest lead is to give the
planner better evidence of what changed.

## What actually happened on Omarchy

On December 16, 2026 we ran four installed apps on stable Omarchy 4.6.1-1.
Each run used a fresh temporary home, session bus and Xvfb display. We
generated a four-page PDF and two images. No keyboard input was involved.
This tested the Linux client under X11, outside a normal Hyprland session.

We specified the intended actions independently of the models. A scripted
provider sent numbered presses to stock Freefall with its local safety
decider, private window sharing, executor and stop control. Each press ran
in a new client session in the same app. We captured the control table and
screen before and after each step. We checked that the recorded control
lines appeared in the actual planner input. We inspected screen contents,
control changes and, for export, the PDF files in the working directory.

| App | Verified completions | Deliberate stops | Other outcomes |
| --- | --- | --- | --- |
| Papers 51.1 | Dismiss search, restore thumbnails, reverse zoom, dismiss editing tools | Leave search open after a correction | |
| Xournal++ 1.3.8 | Leave a page insertion undone and navigate to the original last page, cancel export | End of document, already at first page, disabled Next behind export | One denied, one uncertain Undo |
| Omacalc 0.4.2 | 7 × 6 = 42, revise 8 + 4 to 8 + 5 = 13 | No square root button | One denied |
| Omaview 0.1.2 | | | Edit and Show shortcuts had no visible effect |

The 38 decisions include 33 attempted presses and five scripted stops.
For a stop we withheld the press and checked the resulting state. A stop
demonstrates what the model should do. It does not show autonomous recovery.
The headless client declined two confirmation requests. We kept both denials.
We scored only the first ineffective press in each Omaview run.

The [recordings](eval/replays/apps.jsonl) pair each goal and correction
with its expected control numbers, observations and outcome. The 17
[distinct control tables](eval/replays/app_frames.jsonl) have 10–108
elements. Each row stores number, role, displayed name, rectangle, enabled
state and an optional value. Identical control lists can represent different
states. The temporary home button is renamed Home.

- **Omacalc** exposed identical controls at every step. Only the display
  showed the operands and result. In Papers the opposite happened. Opening
  the editing tools exposed Choose Color and Close Menu, then both vanished.
  The screenshots matched throughout. We verified that change from controls.
- **Xournal++** enabled Redo after Undo, but the status bar still reported
  five pages after an extra five seconds in a fresh run. We left that task
  unverified. In a separate corrected task, navigating to the last page
  showed page four of four. Canceling export dismissed the dialog and left
  only the original PDF with unchanged bytes.
- **Omaview** returned success for both presses. No editor or shortcuts
  appeared. Fresh runs with a five-second additional wait gave identical
  full-screen captures before and after each press. The isolated display
  had desktop portal warnings, so the cause remains open.

## What the models proposed in replay

Gemini 3.1 Flash-Lite saw the goal and the initial table. For a correction
it saw the updated screen, its prior steps and the revised request. We told
it the number of steps for the first three prompts. It saw no future screens
or expected answers. A fourth prompt asked for one next action at a time,
without a length hint, given the recorded prefix and current table.

We replayed the same saved targets for each policy. A model saw only the
target and current control list. We kept the earlier 0.94 threshold, with
no tuning on these tasks. We counted a model proposal even if the executor
would block it. No model drove the desktop. A path ends on the first wrong
pick or premature stop. Only a complete match inherits the recorded outcome.
A different valid route would need its own live verification.

| Planner wording and selection policy | Verified / 8 | Stops / 5 | Early stops | Wrong picks | Picker calls reached |
| --- | ---: | ---: | ---: | ---: | ---: |
| Button names, exact | 6 | 4 | 2 | 1 | 0 |
| Button names, exact then Jev | 6 | 4 | 2 | 1 | 2 |
| Button names, exact then Elephant | 6 | 3 | 2 | 2 | 2 |
| Button names, exact then Liquid | 6 | 4 | 2 | 1 | 2 |
| Anticipate state changes, exact or exact then Jev | 6 | 5 | 1 | 1 | 0 or 2 |
| Describe effects, exact | 2 | 3 | 7 | 1 | 0 |
| Describe effects, exact then Jev | 4 | 4 | 3 | 2 | 19 |
| Describe effects, exact then Elephant | 4 | 2 | 3 | 4 | 18 |
| Describe effects, exact then Liquid | 2 | 4 | 6 | 1 | 17 |
| One step at a time, exact or any fallback | 6 | 5 | 0 | 2 | 0 |

The other five paths in each row ended in the recorded denials, unchanged
screens or uncertain Undo. Model calls count only those a fallback would
reach. We collected every non-NONE target to compare policies offline.
Jev's five runs on each of the first three prompts gave identical fallback
outcomes. Repeating requests tests variability on the same tasks. These
workflows share controls and cannot establish a 2% error bound. The final
three tasks and the alternative prompts were exploratory.

- **Blocked actions.** Exact matching deferred on the disabled Next in the
  export dialog. Elephant proposed it at 99.6%. A disabled control should
  stay ineligible even when the model is confident.
- **Dismiss search.** Search moved from #10 to #12. Pressing it again
  restored the original view. In the descriptive plan Gemini suggested
  Close. Jev proposed #9, the window close button, at 97%. In ten additional
  trials it proposed #9 every time. Appending the existing accessibility
  labels of the three window buttons, including “Close the window”, cut
  confidence to 65–76%. Jev deferred all ten times. In a paired test of
  dismissing the editing tools, it deferred with either format.
- **Replanning.** Accounting for changes in enabled buttons fixed the
  return to page one. Looking at each new screen found Close Menu in the
  editor, but proposed closing the whole window for search. Exact matching
  faithfully followed that mistake. On the corrected sum, the planner
  wanted to clear the calculator. Adding the current display as text still
  gave All clear and 8 in six of six trials, as did six controls.

Median and 95th percentile request times for the four initial runs per
model were 73/99 ms for Jev, 190/253 ms for Elephant and 198/280 ms for
Liquid, excluding the first call in each log (134 warm calls per model).
The 987 recorded requests for this comparison, repeats and follow-ups cost
$0.0541 on OpenRouter, excluding pilots. Only synthetic task text and
sanitized app tables went to hosted models. Screenshots stayed local.

**Next experiment.** On new tasks, give the planner the current state and
the effect it must verify, including auxiliary labels where available.
Check whether it can continue after a correction, reject a stale target
and recover from a press with no observed effect. Compare against exact
matching on the same plans. We have no measurement of saved planner turns
or end-to-end speed yet.

## Reproduce offline

Run from the repository root. The exact baseline needs only the checkout.
The model comparisons use the local evidence archive extracted into the
specified directory. They verify saved requests against their digests.

```sh
data="$HOME/.local/state/tandem/apps"
.venv/bin/python -m tandem.eval.apps "$data" exact plans
.venv/bin/python -m tandem.eval.apps "$data" typesafe/jev-1.16 plans
.venv/bin/python -m tandem.eval.apps "$data" baseten/elephant-1 intent
.venv/bin/python -m tandem.eval.apps "$data" liquid/d1.3 next
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_apps.py
```

The four prompt variants are `plans`, `revised`, `intent` and `next`.
Jev repeats live under `repeat2` through `repeat5`. For a paid run, use
a new directory, prefix the model command with `agent-vault-run` and
append `--collect`. This submits frozen targets and tables to OpenRouter.
