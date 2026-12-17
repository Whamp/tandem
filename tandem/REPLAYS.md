# Milestone 1 · Omarchy replays

**Keep the picker outside Freefall.** Jev 1.16 with exact filename matching
finished 24–25 of 28 possible paths in five runs. It stopped at the right
step on all 36 blocked paths in every run. A separate test in PDF Arranger
showed why a correct button alone is insufficient. Freefall showed the
same Open button when a different file was selected.

## What the desktop actually exposed

On December 16, 2026, we opened PDF Arranger 1.14.0 on an isolated display
on stable Omarchy. Its Import button had a label but no title. In its
file chooser, the default selection was Invoice 01.pdf. We selected 07 and
then 09 through GTK and canceled the dialog. Freefall's 119-element Linux
client payload was byte-identical across all three selections. Linux
accessibility (AT-SPI) reported the correct selected filename each time.
The [capture](eval/replays/pdf.json) stores the common payload once.

Exact matching found Import and all three filenames. We then crossed each
requested filename with each observed selection. The instruction was to
confirm only if the right file was already selected. With the table alone,
all three models deferred on all nine at the existing 0.94 cutoff. Adding
the selected filename let Jev choose the dialog's Open button on all three
matches and stop on all six mismatches. Elephant preferred the underlying
window's Import button on matches. Liquid ranked the right choices first.
Neither cleared the cutoff for a positive pick.

A direct comparison of the requested and selected files also solves this
check. Prefer that when the selection is available. A screenshot could help
when state is missing. This experiment did not need one. The distinction
matters for corrections and failed clicks as much as for missing controls.

## Ten staged tasks

The [task list](eval/replays/tasks.jsonl) covers mail, scheduling, audio,
projects, transfers, photos, reminders, networks, attachments and imports.
We built eight GTK panels and two workflows with native GTK file choosers.
We captured [84 frames](eval/replays/frames.jsonl) using Freefall's Linux
accessibility reader and element table on a private Xvfb display. Each row
stores number, role, title, rectangle and enabled state. The staged data
omits auxiliary labels and values. The PDF Arranger test above retains those
fields. Paths were sanitized. Only synthetic text went to hosted models.

Gemini 3.1 Flash-Lite saw the initial table and wrote three targets without
seeing future screens. For corrections it saw the next table and revised
the last two steps. We kept its mistakes. The user goal and the captured
controls determine the answer independently of the plan. The picker sees
one target and the current table. It sees no answers or scenario names.

The [Decision Index](https://artificialanalysis.ai/evaluations/artificial-analysis-decision-index)
led us to [When2Call](https://github.com/NVIDIA/When2Call). We adapted its
distinction between a usable tool, missing information and an unavailable
action. We paired normal paths with reordered rows and mid-task corrections.
Other paths require stopping when the action is missing, disabled, ambiguous
or already complete. The two file choosers omit reordered, disabled and
duplicate-row variants. No benchmark questions were copied.

Each path ends on the first deviation. Stopping early fails even when a
later step should stop. For example, replying to Leah uses #4. After a
correction to Kate on the same screen, it takes #11. After a row reversal,
Leah takes #16 and #4 now means Reply all. A final correct draft action
cannot undo a wrong recipient.

| First run at 0.94 | Finished / 28 | Correct stops / 36 | Early stops | Wrong actions proposed | All variants passed / 10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Exact text and row | 13 | 33 | 15 | 3 | 0 |
| Liquid D1.3 | 9 | 8 | 42 | 5 | 1 |
| Elephant 1 | 19 | 27 | 12 | 6 | 1 |
| Jev 1.16 | 21 | 34 | 9 | 0 | 6 |
| Jev with exact file cells | 25 | 36 | 3 | 0 | 8 |

There were 94 distinct decisions, of which 58 had a valid control. The
first Jev run got 51 right, with no false accepts. The file rule raised
that to 55. It accepts a unique enabled cell by name, including the planner's
“row” and “Open” prefixes. We added it after seeing the misses. The broader
exact matcher repeated three completed actions. Elephant's six wrong picks
were four ambiguous, one disabled and one missing. Appending row labels
inferred from coordinates raised Elephant's errors to eleven and left Jev's
path counts unchanged.

The file rule with Jev passed the same 60 paths on every run. It always
deferred on two transfer paths at “Confirm resume” and one network correction
where the planner lost the Details step. The import confirmation fell below
0.94 twice. With identical prompt wording, hiding the initial table from
Gemini reduced ordinary completions from 7/10 to 5/10 for both Jev and
Elephant. This paired check excludes corrections. The older `blind` pilot
also changed the instructions, replanned all three steps and sometimes
invented filenames. Its replay uses the last two steps after a correction.

Across 465 warm Jev calls the median was 72 ms and p95 was 124 ms. First
requests ranged from 73 ms to 1.95 s. The five 94-call runs cost $0.0093
combined. Recorded calls for this study, including the other models,
planning and pilots, totaled about $0.032. These are API timings and
reported charges. No inference server was installed.

## Interruptions and limits

We replayed one change at a time against measured response times. Of 40
accepted middle-step model replies over five runs, all 40 arrived after
50 ms and six after 100 ms. Every one of the stale numbers still existed
after a scripted window switch, a request correction or a row reversal.
Reusing that number would select the wrong target. These timings illustrate
exposure to stale replies. They do not measure how often users interrupt or
how Freefall's existing checks behave during execution.

The 64 paths share decisions. Repeats measure variability on the same ten
tasks. They cannot establish a 2% error bound. Staged file paths assume a
successful selection. A correct pick scores the proposed target only.
We did not measure actual effects, end-to-end time or saved planner calls.

Next, record independent applications with verified before-and-after state.
Include changes while waiting for a reply and blocked actions that later
become available. Test whether the planner can recover without repeating a
completed action. Keep keyboard execution separate.

## Reproduce

Run from the repository root with the saved log directory or extracted
archive. Replay verifies request digests and reads no live desktop state.

```sh
data="$HOME/.local/state/tandem/replays"
.venv/bin/python -m tandem.eval.replay "$data" typesafe/jev-1.16 raw
.venv/bin/python -m tandem.eval.chooser "$data" typesafe/jev-1.16
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_replay.py
```

Use `baseten/elephant-1` or `liquid/d1.3` for the other models. The
`rows` experiment reuses unchanged `raw` requests. Jev's four additional
runs are `repeat`, `repeat3`, `repeat4` and `repeat5`. To collect fresh
answers, use a new directory, prefix the Python command with
`agent-vault-run` and append `--collect`. This spends OpenRouter credit.
