# Tandem design

The [voice shortcut](VOICE.md) now uses Freefall's SessionBrain and an
Omarchy client. Jev can resolve a planner's `point` instruction to a
numbered control and check the result. The historical experiments below
predate this integration. Their performance does not describe the shortcut.

## Earlier experiments

The original `pick` grammar was a proposal. [Milestone 0](MILESTONE-0.md) tested stock Freefall
on Omarchy on 2026-12-16. The [first study](MILESTONE-1.md), [follow-up](SELECTION.md),
[multi-step replays](REPLAYS.md) and [application workflows](APPS.md)
leave the picker outside the planner. Keyboard execution is a separate problem.

## Verification experiment

[Milestone 2](MILESTONE-2.md) tests the result of each action. Specify the
expected change, act through Freefall, then read the same window again. Prefer
exact evidence such as a new page number. Use a model experimentally to
interpret wording when the item and freshness are already known. If evidence
is missing or ambiguous, stop the sequence. The [persistent session experiment](SESSIONS.md) tests rechecking a delayed result and replanning a missing button.

## Original picker proposal

A large model plans the task and names each target in words. At each step Tandem
looks for that target in the current app or desktop. If the match is uncertain,
the planner looks again. We will compare simple matching, local models and hosted
decision models before choosing how to do this.

The name comes from tandem skydiving: two jumpers, one harness.

## Omarchy is the only desktop target

Use the live Hyprland bindings, including user overrides, for desktop actions.
On `desktop`, 247 of 256 bindings had descriptions on 2026-12-16. For example,
switching to workspace 3, moving a window there and moving it there silently
have distinct bindings. A unique, known shortcut may need no model call.

App shortcuts depend on focus. This machine also has a list of 74 Chrome
shortcuts. It can tell us how to reopen a closed tab. It cannot tell us which
Save button belongs to the open dialog. For that we still need current app
controls. Measure these cases separately. A binding description alone does
not authorize execution. Only use actions Freefall can check and execute.

Omarchy's [quattro branch](https://github.com/omacom/omarchy/tree/29239a5bd91041f408aa17ce07e92cb4f918c2bb/default/computer/omarchy_computer)
already has two useful interfaces. Neither shipped on this desktop's 4.6.1-1
installation when checked on 2026-12-16.

- [`omarchy agent computer`](https://github.com/omacom/omarchy/blob/29239a5bd91041f408aa17ce07e92cb4f918c2bb/default/agents/skills/omarchy-computer/SKILL.md)
  lists numbered controls with roles, names, states and row context. It can
  reject a changed control or report multiple matches. It defaults to an
  agent workspace. Operating the user's current window requires foreground mode.
- [`omarchy agent browser`](https://github.com/omacom/omarchy/blob/29239a5bd91041f408aa17ce07e92cb4f918c2bb/bin/omarchy-agent-browser)
  lists page controls in a separate Chromium instance. Access to that browser
  does not establish access to an existing signed-in tab.

Check the installed commands before building an Omarchy input method. Use
their control descriptions as examples for the evaluation now. Test what the
native name matcher can resolve before spending a model call on the same task.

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
    S --> C[Match by text or ask a decision model]
    C --> Q{Sure enough?}
    Q -->|yes| G[Becomes press #N and enters the existing safety gate]
    G --> E[Existing executor acts]
    Q -->|no, or none| R[Skip the remaining steps and ask the planner again, with the top candidates]
```

1. Wait for a list of controls that is newer than the last action.
2. Put controls in an open menu or dialog first. The proposed 19-item cap
   above dropped valid controls in the [larger replay](SELECTION.md). Compare
   the full eligible list before imposing a cap.
3. Score the options. A localdive-style model scores one letter per option
   from the first token. A hosted decision API can return probabilities directly.
4. If it is sure, turn the step into an ordinary `press #N` or `type #N "..."`.
5. If it is not, stop the rest of the plan and go back to the planner.

The planner chooses the verb and supplies the text. The picker only chooses
*which control*. This is narrower than localdive, where the small model also decides
what to do next. It avoids two localdive limits: one typed text per task, and no
overall plan.

## Where it fits in Freefall

| Need | What already exists | What is missing |
| --- | --- | --- |
| A step that hands work to a second model | `point "..."` and `Brain._point` in `brain/loop.py`. Each line it returns is checked by the gate. | A `pick` step built the same way |
| Multiple-choice questions with probabilities | `decide/base.py`, OpenAI Decisions and TypeSafe Jev adapters | Test hosted choices and compare with local first-token probabilities |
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

1. **A visible control may have no usable action.** With accessibility enabled,
   Chromium exposed the test button but returned empty action names to Freefall.
   Falkon exposed the same button twice. Check both identity and available actions.
2. **Input depends on the session.** Hyprland shared individual windows but
   its portal gave Freefall no confirmed stop keys. XWayland supported button
   presses in two apps. The Linux command-line client cannot send shortcuts.
3. **Shortcuts and text matching may be good enough.** If so, skip the model.
4. **Confidence may mislead.** A probability of 0.9 is not proof of 90% accuracy.
   Set the threshold from measured results.
5. **A retry can repeat a successful action.** Freefall missed a small counter
   change after a press. Check fresh app state before repeating an action.
6. **The command grammar exists twice.** The Rust port in `clients/brain/lines` is
   tested against the Python one, so a new verb must be added to both.

## Not in scope

Voice changes, new overlays, training a model, a local-only planner, renaming the
app, supporting other desktops and letting the picker choose actions by itself.
