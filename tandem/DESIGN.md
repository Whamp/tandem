# Tandem design

Status: proposal, 2026-12-16. Nothing here is built.

## The idea

A large model plans the task and names each control in words. A small local model
finds that control on the current screen. When the small model is unsure, the large
model looks again.

The name comes from tandem skydiving: two jumpers, one harness.

## What this should improve

Freefall's planner can already act on a control by number (`press #12`), but only on
controls in the screen it was shown. When a menu opens or a page loads, it needs
another planner call to learn the new numbers.

Tandem lets the planner write steps for screens it has not seen yet:

```text
pick press "the File menu"
pick press "Export as PDF"                      <- not on screen when this was written
pick type "the file name field" "q4-report"
pick press "the Export button"
```

**The claim to test:** fewer planner calls and less time per task, with no more wrong
actions than unmodified Freefall.

## How a `pick` step runs

```mermaid
flowchart TD
    P[Planner writes: pick press 'Export as PDF'] --> L[Read the current list of controls]
    L --> S[Shortlist up to 19 controls, plus 'none of these']
    S --> C[Small model answers with one letter]
    C --> Q{Sure enough?}
    Q -->|yes| G[Becomes press #N and enters the existing safety gate]
    G --> E[Existing executor acts]
    Q -->|no, or none| R[Skip the remaining steps and ask the planner again, with the top candidates]
```

1. Wait for a list of controls that is newer than the last action.
2. Build the shortlist. Controls in an open menu or dialog come first.
3. Ask the small model for one token. Read the probability of each letter.
4. If it is sure, turn the step into an ordinary `press #N` or `type #N "..."`.
5. If it is not, stop the rest of the plan and go back to the planner.

The planner chooses the verb and supplies the text. The small model only chooses
*which control*. This is narrower than localdive, where the small model also decides
what to do next. It avoids two localdive limits: one typed text per task, and no
overall plan.

## Where it fits in Freefall

| Need | What already exists | What is missing |
| --- | --- | --- |
| A step that hands work to a second model | `point "..."` and `Brain._point` in `brain/loop.py`. Each line it returns is checked by the gate. | A `pick` step built the same way |
| Multiple-choice questions with probabilities | `decide/base.py`: `Question(kind="choice")`, `Answer.probabilities` | A backend that reads token probabilities from a local server |
| Numbered controls | `elements.py`: up to 150 per screen | A shortlist builder |
| Refusing a control that changed | The client's `stale_target` check | Nothing |
| A comparison without a model | `live/resolve.py` matches names by text | A test set |

Do not set thresholds from the existing `structured:` backend. Its probabilities are
numbers the model writes in its reply, not measured token probabilities.

## Why fork Freefall

| Option | Verdict |
| --- | --- |
| **Fork Freefall** | **Chosen.** The planner, safety gate, stop control, numbered controls and second-model step exist. The new part is small. |
| Fork localdive | Rejected. We would have to build the planner, streaming and most of the safety layer. |
| Start fresh | Rejected. Most of the work would repeat what Freefall has, before testing the idea. |
| Offer it to upstream | Later, if it works. The small-difference rule keeps this possible. |

The cost is upstream's pace: 50 commits in its first two days, 27 of them touching
`brain/loop.py`. Hence the pinned base and the few hooks.

## Known risks

1. **Apps may show no controls.** On 2026-12-16, Chromium and T3 Code on `desktop`
   exposed no controls through Linux accessibility. Without a list, the picker cannot
   work. Chromium may need to start with accessibility turned on; this is untested.
2. **Freefall is unproven on Hyprland.** Its docs say the Wayland portals have not
   been run. This desktop has no RemoteDesktop portal, which Freefall's pointer mode
   needs on Wayland. That leaves its Background mode, which acts through
   accessibility inside one app.
3. **Text matching may be good enough.** If so, the small model is not worth adding.
4. **Confidence may mislead.** A probability of 0.9 is not proof of 90% accuracy.
   Set the threshold from measured results.
5. **The replan check may interfere.** Freefall stops a plan when the screen changes
   unexpectedly. A `pick` step expects change, so the two need a clear rule.
6. **The command grammar exists twice.** The Rust port in `clients/brain/lines` is
   tested against the Python one, so a new verb must be added to both.

## Not in scope

Voice changes, new overlays, training a model, a local-only planner, renaming the
app, and letting the small model choose actions by itself.
