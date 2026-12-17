# Milestone 2 · Persistent sessions

Current results use [DeepSeek 1214 and Terra at low effort](PLANNERS.md).

**The same ten verified steps took a median of 505 ms each, down from
1,194 ms with the stock persistent client.** In the final run Gemini planned
seven tasks inside active Freefall sessions. All seven reached the requested
states. The median task took 2.37 seconds from the first planner request
through verification of the final result. These small tests cover two
document apps on an isolated X11 display on stable Omarchy.

## What changed

Each workflow now uses one Freefall brain, one Linux client, one app and one
Cua Driver process. The experimental provider asks Gemini 3.1 Flash Lite
for a short sequence of button names paired with expected outcomes. It
resolves one button at a time against the current table. A press goes
through Freefall's gate, private background executor and stop control.

The stock client refreshes once a second. A fast turn could still see the
previous page. The [Linux client change](../clients/core/src/runner.rs)
brings the next capture forward to about 200 ms after a successful background
accessibility action, or earlier if already due. It leaves dry runs and other
platforms alone. Immediate captures sometimes caught the old toolbar. A 100 ms
delay still required three slow rechecks in Papers.

In the experiment we shortened the brain's normal response wait from 1.5 s
to 450 ms. The client refresh and Cua check run concurrently after Freefall
acknowledges the press. A shorter wait alone never authorizes the next press.
The [verifier](eval/persistent.py) requires a newer Freefall table, the
requested role and label, and two stable Cua samples in the original window.
If Cua sees the result before the client, the harness waits for a replacement
table and checks again. It never repeats an unverified press.

Only the Linux refresh change is part of the client. The experimental
provider, shorter wait and hosted calls remain outside normal Freefall.
The provider uses a test adapter for one session at a time. Live scripts,
timings, responses and screenshots are in the local evidence archive.
No screenshots went to OpenRouter. All work used generated documents and
temporary profiles. Keyboard execution remains separate.

## Timing experiment

All measurements below use release builds. We froze the planner outputs for
the timing comparison. Four routes cover page navigation, zoom, a mix of
navigation and zoom, and opening and closing the Papers editing toolbar.
Every timing starts just before issuing a press and ends after verification.
It excludes initial planning, app launch, client setup and teardown.

| Configuration | Verified | Median | Slowest |
| --- | ---: | ---: | ---: |
| Stock persistent client, default wait | 10/10 | 1,194 ms | 1,203 ms |
| Earlier refresh and shorter wait | 10/10 | 505 ms | 853 ms |

This is a 58% reduction for the combined changes. The earlier
[restart-per-press study](MILESTONE-2.md) used a debug build and a separate
control reader, so it is only historical context. The timing experiment
did not isolate the contribution of each change.

We also froze 14 positive routes and two negative tests. Thirteen positive
routes finished. Search stopped on an unavailable second button. Across 36
verified presses the median was 501 ms and the 95th percentile was 794 ms.
The median acknowledgement alone was 122 ms. The two negative routes stopped
after one press each. Next reached page 2 when we deliberately required page
4, and Omaview Edit never exposed Rotate. Four new combinations of page and
zoom actions all succeeded. These use familiar controls in a familiar app.

## What the planner learned to specify

Asked for exact labels, Gemini guessed 125% for the first zoom increment.
Xournal++ produced 110%, then 121%. For relative requests the planner can
now predict an increase or decrease. Code compares a unique percentage slider
before and after, and checks the actual new value with Cua. A request for
actual size still requires exactly 100%. The planner supplies a page number
and code retains the current document's page-count format.

The prompt supplies supported button names and previously observed panel
labels. These app-specific hints matter. The experiment does not establish
that the model can predict an unfamiliar app's interface from scratch.

## Live planning and recovery

The first live pass finished six of seven tasks. In Papers, Gemini proposed
Close Menu after opening search. That button belongs to editing. Asking for
a new plan repeated the bad step. We then kept the required result fixed
(the page list must return) and asked for just one available button. Gemini
chose Search. The second press closed the panel, and the page list returned.
This worked in a separate recovery test and again in the final seven-task run.

| Task in the final run | Verified presses | Total including planning |
| --- | ---: | ---: |
| Jump to the end and zoom in | 2 | 1.69 s |
| Open and dismiss editing tools | 2 | 2.14 s |
| Zoom in, jump to the end, restore 100% | 3 | 2.37 s |
| Next page, zoom in, next page | 3 | 2.37 s |
| Next page, last page, first page | 3 | 2.39 s |
| Last page, first page | 2 | 2.43 s |
| Open and dismiss search, including recovery | 2 | 3.74 s |

The median first planner call took 771 ms. The 17 verified presses took a
median of 568 ms. Search needed one fresh observation and a second planner
call of 564 ms. The reported total includes these delays. The 56 hosted
requests across development and measurement cost about $0.0076.

[Offline tests](../tests/test_tandem_persistent.py) compare each of the seven
routes with the intended page, zoom and panel states independently of the
planner's proposed success criteria. We observed no false confirmations on
those routes. The sample is small and the recovery task was reused during
development. Next, test interruptions, corrections and recovery in other
apps. Measure how often the desired outcome was specified correctly before
optimizing further.

## Replay

From the repository root, run these commands with the development environment.
The [recordings](eval/replays/sessions.jsonl) contain only relevant labels,
observations and timings. Replay sends no input and makes no network requests.

```sh
.venv/bin/python -m tandem.eval.persistent
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_persistent.py
```
