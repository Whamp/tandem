# Milestone 2 · How do we know an action worked?

[Persistent sessions and planner-written expectations](SESSIONS.md) follow this first study.

**Check the result before continuing.** In a live test on stable Omarchy,
a press of Next succeeded but landed on page 2 when the test required page 4.
Tandem stopped the script there. For visible facts such as a page number,
a direct check worked well. For unfamiliar status messages, Jev is worth testing
further. The planner, safety gate and executor remain unchanged.

## What changed in the evaluation

[Milestone 1](MILESTONE-1.md) asked which action to take. The [app
replays](APPS.md) checked choices against outcomes we had already recorded.
The model did not have to decide whether the outcome was visible before
continuing. The first Jev probe asked about 21 before/after pairs. We kept
those pairs, expanded the cases and compared five models on identical inputs.

We now test two separate capabilities. A live script must actually withhold
the next press. In offline replay a model must recognize the intended change,
the resulting state and the relevant item. This does not test whether a
planner can write a good expectation or recover from a failed check.

## Live checks on December 16, 2026

We used [Cua Driver](https://cua.ai/docs/cua-driver/what-is-computer-use)
0.62.1 as an observer. Each run used a fresh Xvfb display, temporary home and
accessibility bus. We exercised installed Linux apps outside the normal
Hyprland session. Stock Freefall pressed a unique enabled button using its
scripted provider, safety decider, private app sharing, executor and stop control.

Before acting, the script required the expected label to be absent. It called
Cua's `verify_state` for the same process and window, requesting two consecutive
matches with a 600 ms timeout. The [check](eval/checkpoint.py) required a
stable result with the exact label and agreement from a new Freefall table.
A failed or ambiguous check ended the route. No hosted model operated the apps.

| Scripted route | Observation | Decision |
| --- | --- | --- |
| Xournal++ page 1 → 2 → 4 → 1 | Three exact page labels | Finished |
| Papers editing tools | Close Menu appeared, then Edit Document returned | Finished |
| Xournal++ Next, deliberately require page 4 | Page 2 appeared | Stopped |
| Omaview Edit | Rotate never appeared | Stopped |
| Xournal++ zoom 100% → 110% → 100% | 100% matched both a button and a value | Stopped, then finished on a fresh run scoped to the slider |
| Papers search | Both a group and a label matched Perform a Search | Stopped, then finished on a fresh run scoped to labels |

The [14 observations](eval/replays/checkpoints.jsonl) include both reruns and
retain the relevant before/after labels. Of 12 actual changes, ten were
confirmed and two ambiguous results caused a stop. Both negative checks
stopped. These are repeated, hand-specified examples. The scoped reruns
use information learned from the failures.

Successful Cua calls took 223–315 ms. From starting the press through the
fresh Freefall read, successful steps took 2.46–3.20 seconds. This harness
restarted the brain and client for every press. Measure a persistent session
before drawing conclusions about interactive speed.

Prefer a positive sign of the new state. When Papers closed search, the
missing search label alone was inconclusive. The return of the page list
(label 1 in this fixture) was observable. That label alone would be weak on
another screen. In a separate Omacalc probe the screenshot showed 13 while
the controls omitted the result. A local screenshot or another source of
evidence may be necessary there. Both readers rely on accessibility data.

## Model comparison

Each request batched three probability questions about the change, final
state and context. We used the earlier pilot cutoff of 0.94 for each answer.
It is an experimental cutoff, not a calibrated probability of success. The
reported ranges are two runs of the same cases. Repeats measure variation
and add no independent tasks.

**110 before/after pairs.** Ten positive transitions use real Papers and
Xournal++ observations. We paired those frames with unchanged or different
results for 17 negatives. Three evidence gaps cover a stale page count,
a missing calculator value and zoom information lost when geometry was
removed. The remaining 80 pairs use staged GTK panels from eight tasks,
including corrections, wrong items and pre-existing completion messages.
These are constructed examples, not 110 live actions.

| Model | Real changes / 10 | All changes / 34 | Warm p95 in ms, runs 1 and 2 |
| --- | ---: | ---: | ---: |
| Jev 1.16 | 7–8 | 7–8 | 107, 132 |
| Elephant 1 | 7 | 7 | 327, 217 |
| Mammoth 1 | 7 | 11 | 304, 256 |
| Joey 1 | 2 | 2 | 189, 193 |
| Liquid D1.3 | 9 | 9 | 264, 265 |

Requiring all three answers produced no confirmations on the 73 negative
or three inconclusive pairs. **No model would complete any of the eight
open-then-finish panel routes.** Asking which item was active often led to
deferral. Accepting any screen change would have approved 31 wrong results
and one inconclusive result. Using only the final-state question gave Jev
15 false confirmations per run. Lowering the cutoff to 0.70 recovered more
successes here but produced false confirmations in the next study.

**96 new synthetic status examples.** We then wrote 12 tasks with explicit
item and status fields. Each has two successes (literal and paraphrased),
five negatives (near miss, failure, pending, wrong item and already done)
and one missing status. Code first requires the requested item before and
after, plus a changed, nonempty status. It accepts known success text and
leaves 48 unfamiliar messages for a model. We reused the batched final-state
answer to simulate this policy. Every example was actually sent to each model.
The time column measures the whole hosted request, excluding the first call
of each file. It excludes desktop observation.

| Policy | Confirmed / 24 | Wrong / 60 | Waited then confirmed / 12 | Warm p95 in ms |
| --- | ---: | ---: | ---: | ---: |
| Exact text only | 12 | 0 | 0 | No call |
| Exact + Jev | 23 | 0 | 11 | 122, 94 |
| Exact + Elephant | 22–23 | 0 | 10–11 | 219, 242 |
| Exact + Mammoth | 22 | 0 | 10 | 250, 192 |
| Exact + Joey | 16 | 2 | 2 | 196, 192 |
| Exact + Liquid | 24 | 1 | 11 | 224, 226 |

The wait test pairs a pending observation and a later paraphrased success
against the same initial state. It gives no credit for advancing early.
Liquid approved “Saving in America/New_York”. Joey approved “Saving recording”
and “Switching to read-only mode”. Jev deferred on the completed Eastern Time
message. All hybrid policies rejected the 12 missing statuses in code.
Zero errors in this small, correlated set does not establish a safe error rate.

The 2,060 scored OpenRouter responses cost $0.02753 in total. Bison and
Nemotron hit rate limits and lacked complete runs. We excluded them.
Interrupted second runs resumed with only missing cases. No screenshots
or private desktop data were sent. The models saw generated task text and
control labels from test documents. Logs contain model revisions and usage.

## Reproduce

Run from the repository root with the development environment active.
The tests need no network or live desktop. For saved responses, set
`RUN` to the extracted `first` or `second` directory.

```sh
python -m pytest -p no:cacheprovider tests/test_tandem_effects.py
python -m tandem.eval.verify "$RUN" typesafe/jev-1.16
python -m tandem.eval.verify "$RUN" typesafe/jev-1.16 --status
```

Replay validates every request digest and rejects duplicate, missing or
invalid answers. Add `--collect` only for an authorized paid run through
the OpenRouter proxy in a new directory. The [plan](PLAN.md) tracks the
next experiment with planner-written expectations and recovery on unseen tasks.
