# Picking the right control when the requested action may be missing

**Keep the picker out of the executor.** On December 16, 2026, Elephant got
better at abstaining, but still substituted nearby actions. Showing the whole
list recovered many more valid actions than tuning the word matcher. Use
explicit row identity and enabled state when available. Try Jev 1.16 and
Liquid D1.3 alongside Elephant in the next replay.

## What changed after independent review

The [first result](MILESTONE-1.md) applied to the cutoffs we chose. It did
not rule out other cutoffs. The 96 calibration calls missed several hard
pairs and had no paraphrased missing or ambiguous requests. A stricter cutoff
can make those old results look good. Both old sets are now development data.

The original control lists had four to six items. None tested retrieval.
Baseline matching absorbed the initial row reversals. Real Freefall controls
can lack the row labels we supplied. The first Gemini comparison was one
unthresholded text choice with reasoning disabled. Neither that test nor
word overlap on mock elements measured a full planner.

We now separate wrong choices when an answer exists from false matches when
it does not. We report model picks separately from literal matches. A 50%
missing rate is a stress test. It is not a workload estimate. Reversals and
related requests share tasks. Do not count them as independent evidence of a
2% error rate. Even zero errors on 80 independent picks would have a 95%
Wilson upper bound of about 4.6%.

## Elephant and ambiguity

On the original 492 unresolved calls, Elephant at 0.82 got 272 right and 18
wrong. Removing candidates before the call gave 269 right and 23 wrong.
For example, hiding ambiguous buttons led to “Skip ad” for a request to skip
the intro. Checking the proposed pick afterward gave 272 right and 11 wrong.
At 0.94, that check left 248 right and 3 wrong. We fixed 0.94 here before
running the [contrast cases](eval/contrast.txt). We used the same number to
compare models. It does not calibrate their probabilities to the same risk.

The new test uses 30 families of similar actions or duplicate buttons. Each
has four requests in two orders, with a constant list size within the family.
Some actions overlap the first study. Each row below has 120 possible picks
and 120 requests that should defer. A flip includes a change to or from
deferral when only the order changed.

| Policy | Correct | Wrong target | False match | Deferred | Flips / 120 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Elephant 0.82 | 110 | 1 | 21 | 108 | 6 |
| Elephant 0.82 with checks | 108 | 1 | 18 | 113 | 5 |
| Elephant 0.94 | 102 | 0 | 8 | 130 | 2 |
| Elephant 0.94 with checks | 100 | 0 | 8 | 132 | 2 |
| Elephant 0.94 with stricter prompt | 95 | 0 | 3 | 142 | 4 |
| Jev 1.16 at 0.94 | 80 | 0 | 0 | 160 | 4 |
| Liquid D1.3 at 0.94 | 87 | 0 | 1 | 152 | 4 |

The [checks](eval/filtering.py) look for competing rows, conflicting numbers,
directions, bulk operations and silent moves. They failed to generalize.
“Respond to everyone” lost a valid “Reply all” match. Elephant still chose
“Close other tabs” when asked to close only the tabs to the right. The
[stricter prompt](eval/study.py) describes what makes a substitute wrong.
We wrote it after inspecting the results, so its 3/98 error rate needs an
independent retest. Warm p95 was 300 ms for regular Elephant, 191 ms in the
separate strict run, 141 ms for Jev and 240 ms for Liquid. Service load
varied. Do not attribute the latency difference to wording.

## The shortlist dropped the right control

Of 48 original desktop paraphrases, 46 had their exact gold description in
the 247 live Omarchy bindings. We excluded the pair for “Close all windows”.
Word overlap retained 45/46 on the small list, 29/46 on the live list and
25/46 when reversed. Across 100 shuffles it kept 22–33. This was an offline
label check. No binding or private desktop content went to a model.

We then pooled 90 synthetic controls from both old sets. Each request had
one run with the target and one with “Preferences” replacing it. The same
per-task shuffle was used in both arms. These lists test scale, not the mix
in a real app. The top 19 contained only 24/90 valid targets. All 90 options
plus NONE fit in a single hosted choice question. Each entry below shows
the change from 19 to 90 at 0.94.

| Model | Correct / 90 | Wrong target / 90 | False match / 90 | Warm p95 ms | Cost for 180 calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Elephant | 21 → 74 | 5 → 0 | 6 → 7 | 201 → 222 | $0.0021 → $0.0069 |
| Jev 1.16 | 18 → 72 | 3 → 0 | 3 → 3 | 112 → 106 | $0.0023 → $0.0064 |
| Liquid D1.3 | 20 → 56 | 1 → 0 | 1 → 0 | 238 → 238 | $0.0006 → $0.0017 |

A preliminary run with a different question ID gave 74, 70 and 56 correct
on the full list. Elephant's strict prompt gave 70 correct and 5 false
matches. No full-list run here included 247 live shortcuts.

## When an image helps

[The fixture](eval/screens.py) renders 12 three-row panels in seven states.
We moved the requested action between rows, disabled it or put it only in
another row. For each model the options had the same IDs. We supplied labels
alone, labels with row and enabled state, or labels plus a 512 × 320 synthetic
image. The disabled state was visibly labeled. These are clean, lettered
buttons. There was no screenshot capture, OCR pipeline or real app control.

Each cell gives **correct picks out of 36 / false matches out of 48 / warm
p95 in ms** at 0.94. No accepted pick chose the wrong available control.

| Model | Labels only | Row and state | Image |
| --- | ---: | ---: | ---: |
| Elephant | 1 / 2 / 184 | 24 / 0 / 182 | 36 / 4 / 320 |
| Jev 1.16 | 0 / 1 / 85 | 36 / 0 / 101 | 36 / 0 / 264 |
| Liquid D1.3 | 0 / 0 / 299 | 10 / 0 / 276 | 36 / 0 / 368 |

All four Elephant image errors chose an action from another row. None chose
a disabled control. Jev got the structured and image cases right even without
a cutoff. Labels alone deliberately omit the deciding fact. A deterministic
row and enabled-state lookup is sufficient when the metadata is trustworthy.
An image may recover missing context. It cannot authorize an unavailable
action. These are single calls. A second call after trying text costs extra.

## What the Skydive demo suggests

[The calendar sequence](https://youtu.be/PTuBIC_1tmc?t=9) moves Crit after
the user asks about Creative review. We tested 12 calendars with and without
a prior selection, with the new event present or missing. This simulates
planner output and stale focus, not a live interruption. At 0.94 Elephant
went from 12/12 valid picks to 7/12 with the previous selection supplied.
It made five false matches across the 24 missing cases. Checking the exact
name after “named” removed all five and kept 19 correct. This wording rule
was added after seeing the cases. Liquid got 22/24 available picks and Jev
2/24, both without false matches. A unique exact name suffices in these
templates. Jev's low coverage is why we should keep more than one candidate.

[The map and email sequence](https://youtu.be/PTuBIC_1tmc?t=46) and
[the shader recording](https://youtu.be/PTuBIC_1tmc?t=93) require retaining
context across apps and choosing image regions. A control name alone cannot
specify a crop. The film is edited. [OpenAI's description](https://openai.com/index/meet-skydive/)
also distinguishes reaction time from task completion. Next, replay actual
planner output and changing Omarchy control lists on a synthetic workspace.
Change the target mid-task, delay the next screen, and check the final
artifact and draft recipient. Measure obsolete actions, planner calls, time
to first correct visible change and time to verified completion. Keep
keyboard execution separate. A correction or a gesture never bypasses the gate.

## Replay

The [Jev Decision Index](https://huggingface.co/spaces/multimodalart/jev-decision-index)
led us to check smaller models. Its December 12 data lists Starlord 2B v2.1
Preview at 10.4 ms median and 52.9 ms p95 on an RTX PRO 6000. We found no
Starlord listing on OpenRouter. We measured hosted calls, including parsing,
proxy and image rendering where applicable, excluding each client's first
call. Versions were Elephant 1 (20261021), Jev 1.16 (20261216) and Liquid
D1.3 (20261210). Bison hit HTTP 429 and was excluded. Failed requests do
not count as abstentions. The 2,700 main calls cost $0.03095. All logged
runs including pilots, reruns and stricter prompts cost about $0.088 before
small unlogged setup probes.

Run from the checkout on desktop. Image replay needs rsvg-convert and
Liberation Sans to reproduce the request digest. The logs stay outside Git.

```sh
data="$HOME/.local/state/tandem/selection"
python=.venv/bin/python
for model in baseten/elephant-1 typesafe/jev-1.16 liquid/d1.3; do
  for study in contrast focus short all labels structured image; do
    "$python" -m tandem.eval.study "$study" "$model" "$data/${model#*/}-$study.jsonl"
  done
done
for study in contrast focus all; do
  "$python" -m tandem.eval.study "$study" baseten/elephant-1 "$data/strict-$study.jsonl" --strict
done
"$python" -c 'from pathlib import Path
from tandem.eval.study import replay_filters
root = Path.home() / ".local/state/tandem"
replay_filters(root / "m1", root / "selection")'
```

For a paid repeat, use a new log path and add `--collect` under
`agent-vault-run`. Online collection is separate from the offline tests.
