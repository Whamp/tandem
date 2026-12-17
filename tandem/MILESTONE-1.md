# Choosing a control on Omarchy

**Keep the text matcher and defer uncertain requests.** At the original cutoffs,
none of the three decision models met all [targets](PLAN.md) on 2026-12-16.
The [independent review and follow-up](SELECTION.md) found that calibration
and list size materially changed the results. The planner, safety checks
and keyboard execution stayed unchanged.

The main failure was accepting a nearby action when the right one was missing.
For example, Elephant chose “Move window to workspace 3” with probability 0.995
when asked to move the window **silently**. The available action would change
the user's workspace. In a second test it chose “Sign out everywhere” with
probability 0.938 when the request concerned one session. Neither action ran.

## First comparison

I held out 300 cases from 52 tasks. Of 212 requests with a valid answer, 210
kept that answer in the 19-option shortlist. I counted both misses in the results.
The other 88 requests required deferral. A correct deferral earns no coverage.

| Method | Accepted | Correct | Wrong | Deferred | Error among accepted (95% interval) | Added correct / 300 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Unique text match | 92 | 92 | 0 | 208 | 0% (0–4.0%) | — |
| + Elephant | 207 | 201 | 6 | 93 | 2.9% (1.3–6.2%) | 36.3% |
| + Bison | 213 | 205 | 8 | 87 | 3.8% (1.9–7.2%) | 37.7% |
| + Joey | 120 | 119 | 1 | 180 | 0.8% (0.1–4.6%) | 9.0% |
| + Gemini planner | 222 | 208 | 14 | 78 | 6.3% (3.8–10.3%) | 38.7% |

The target was at most 2% wrong and at least 20 percentage points more correct
selections than text alone. Joey missed the coverage target. The others missed
the error target. For context, Freefall's [word-overlap resolver](../src/freefall/live/resolve.py)
at its default settings accepted 146 and got 53 wrong on the same lists.

Of the 208 unresolved cases, 16 had changed focus. The Chrome shortcuts were
ineligible and all methods deferred. Each model saw the other 192. The table
counts only what the model added, including errors hidden by a combined average.

| Fallback | Accepted | Correct | Wrong | Deferred / 208 | Error | Desktop, Chrome, control errors |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Elephant | 115 | 109 | 6 | 93 | 5.2% | 4, 1, 1 |
| Bison | 121 | 113 | 8 | 87 | 6.6% | 4, 0, 4 |
| Joey | 28 | 27 | 1 | 180 | 3.6% | 1, 0, 0 |
| Gemini | 130 | 116 | 14 | 78 | 10.8% | 3, 0, 11 |

## Fresh control tasks

The first set had few errors on visible controls. To check whether that held,
I added 60 new tasks with 360 cases, including paraphrased requests for missing
actions and duplicate buttons in different rows. I kept the original cutoffs.
Text alone handled 60 cases correctly. Of the 300 remaining, 180 had an answer.

| Fallback | Extra correct | Wrong | Deferred / 300 | Combined error (95% interval) | Error on model picks |
| --- | ---: | ---: | ---: | ---: | ---: |
| Elephant | 163 | 12 | 125 | 5.1% (2.9–8.7%) | 6.9% |
| Bison | 177 | 19 | 104 | 7.4% (4.8–11.3%) | 9.7% |
| Joey | 54 | 1 | 245 | 0.9% (0.2–4.8%) | 1.8% |
| Gemini | 176 | 88 | 36 | 27.2% (22.6–32.3%) | 33.3% |

All 12 Elephant errors came from missing (9) or ambiguous (3) targets. As a
separate diagnostic I deferred when multiple rows offered the same label and
the request did not name exactly one row. This left 9, 12, 1 and 38 errors
respectively, with no loss of correct picks in these examples. A word can
also be a row name, so this rule can still misread a phrase like “Mix up
the playback order” when one row is called Mix.

## Time and cost

Times include preparing the request, the vault proxy, OpenRouter and parsing
the reply. The first call on each new client is separate. It measures connection
startup, not a server-side model load. Each model ran sequentially with its own
connection. Different models ran concurrently. The target was 95% under 300 ms.

| Model | First call (ms) | Median / p95 (ms) | Under 300 ms | Fresh set median / p95 (ms) | USD per 1,000 extra correct picks |
| --- | ---: | ---: | ---: | ---: | ---: |
| Elephant | 227 | 173 / 197 | 99.5% | 173 / 205 | 0.0164 |
| Bison | 224 | 173 / 210 | 97.9% | 172 / 211 | 0.0451 |
| Joey | 186 | 172 / 196 | 99.0% | 172 / 208 | 0.0189 |
| Gemini | 800 | 644 / 837 | 0% | 637 / 873 | 0.0760 |

Cost per correct pick includes calls that deferred or missed on the initial
held-out set. The 2,592 logged requests cost $0.04362 in total, excluding
small setup probes. There were no request or parsing failures. BaseTen returned
`elephant-1-20261021`, `bison-1-20261120` and `joey-1-20261029`. Google
returned `gemini-3.1-flash-lite`, Freefall's default planner model. The hosted
responses did not report quantization or peak GPU memory.

## Method and limits

- [Initial tasks](eval/targets.txt) use public Omarchy and Chrome shortcut
  descriptions and invented controls. All examples are synthetic. Each task
  stays in one split. Every third task per group went to calibration (150 cases).
  [The expansion](eval/validation.txt) was held out entirely.
- The baseline requires one ordered token match after Freefall normalization
  and dropping “the”, “for”, “a” and “this”. Rows include their container name.
  We collected nonliteral cases even when the baseline could resolve a row.
  Only unresolved cases contribute to fallback metrics.
- All four models got the same options and a “none” choice. Gemini returned an
  option ID in a single text turn. This measures selection only. It does not
  reproduce the full planner loop, screenshots, live focus changes or task time.
- The [Decisions API](https://openrouter.ai/docs/guides/features/decisions)
  returned option probabilities. I used the selected option's probability.
  On 96 calibration calls, I maximized correct model picks subject to at most
  2% wrong among accepted model picks, breaking ties toward higher cutoffs.
  Elephant used 0.82, Bison 0.67 and Joey 0.95. A “none” choice always defers.
- The intervals are approximate 95% Wilson intervals per accepted case.
  Variants share tasks, so the intervals can understate uncertainty. The
  synthetic mix cannot establish error rates for a real desktop workload.

## Replay

Run from the repository root with the [development environment](../AGENTS.md).
The recorded calls live outside Git on desktop. Both reports work offline.

```sh
data="$HOME/.local/state/tandem/m1"
.venv/bin/python -m tandem.eval.report "$data"
.venv/bin/python -m tandem.eval.report "$data" --validation
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_eval.py
```

To collect new results, this separate command spends OpenRouter credit.
The vault supplies authentication. No private desktop state is read.

```sh
data=$(mktemp -d)
mkdir "$data/validation"
for model in baseten/elephant-1 baseten/bison-1 baseten/joey-1 google/gemini-3.1-flash-lite; do
  agent-vault-run .venv/bin/python -m tandem.eval.hosted "$model" "$data/${model#*/}.jsonl"
  agent-vault-run .venv/bin/python -m tandem.eval.hosted "$model" "$data/validation/${model#*/}.jsonl" --validation
done
```
