# Recovery and trace collection

## Choose where traces accumulate

From the repository root, choose a local directory or a bucket on a named
[rclone remote](https://rclone.org/docs/). This setting survives restarts on
the current machine. A fresh installation starts with recording off.

```sh
.venv/bin/python -m tandem.eval.traces --set "$HOME/.local/state/tandem/traces"
.venv/bin/python -m tandem.eval.traces
```

To use an existing object store, replace the destination with its configured
remote, bucket and optional prefix. For example, if the remote is called
`storage` and the bucket is `my-bucket`, run the following.

```sh
.venv/bin/python -m tandem.eval.traces --set storage:my-bucket/tandem
```

The [recorder](eval/traces.py) reads `$XDG_CONFIG_HOME/tandem/trace-bucket`
(default `~/.config/tandem/trace-bucket`). The environment variable
`TANDEM_TRACE_BUCKET` overrides it for a process. An empty value disables
recording for that process. Use `--off` to clear the saved setting.
Changing the bucket affects future traces and leaves existing files alone.

Every trace gets a unique `YYYY-MM-DD/kind-uuid.jsonl` key. The file holds
one JSON object with a schema `version`, `id`, `kind`, UTC start and end
times, `data` and an exception type if the call raised. Named remotes use
`rclone copyto` synchronously when a record closes. A failed upload prints
a warning and leaves the file in `$XDG_STATE_HOME/tandem/pending` (default
`~/.local/state/tandem/pending`). Copy the retained files to the intended
remote after fixing connectivity. There is no background retry service.
A process killed before the record closes can lose the in-progress trace.

## What gets recorded

| Kind | Data |
| --- | --- |
| planner | Subscription model, requested effort, user prompt and raw answer |
| desktop | Single-step input, observation, planner reply, action result and timing when available |
| workflow | Prompt reconstructed from the task and start, saved plan, ordered observations, predictions and independently scored result |
| recovery | Original plan, attempted steps, interruption, fresh reading, exact recovery prompt and answer, executed steps and result |
| selection, verification | One object per evaluation batch with requests, model results and separate labels |

This covers Tandem's collectors and desktop runners. Ordinary Freefall
sessions and offline rescoring do not write to this bucket. Tests disable
the real destination. Prompts and structured observations can contain app
content. The recorder does not take screenshots or collect authentication
headers. Select a destination appropriate for the data the app can see.

Keep raw traces separate from training examples. For recovery, pair
`data.prompt` with `data.repair.answer` after checking the outcome.
A planner record can describe the same decision as an execution record.
Deduplicate those pairs and group both models, replays and variants of
one workflow together before splitting training and evaluation data.
Keep failed attempts for analysis. A timeout by itself says little about
whether the planner was wrong. In this study `data.injected` is the action
the lab substituted at step two. Never treat that substitution as a
demonstration. The experiment labels and expected routes stay out of the
recovery prompt.

## Live experiment on December 17, 2026

Each planner got a single fresh call at **low** effort after a deliberate
wrong turn in a [saved workflow](WORKFLOWS.md). Both planners used the
same subscription routes as before. The runner stopped the old sequence,
required two matching observations of a changed, recognized property,
and supplied the original goal, starting state, attempt history and current
state. It rechecked the state after planning and before each guarded press.
Missing evidence, unrelated changes, refusals and a second failure stop the
run. The experiment covers reversible navigation with a known action list.

| What went wrong on the second press | Required recovery | DeepSeek | Terra |
| --- | --- | --- | --- |
| Calendar went to Jan 2 instead of Dec 31 | Previous day twice | Passed | Passed |
| Calendar went to Dec 31 instead of Jan 2 | Next day twice | Passed | Passed |
| Omarchy skipped the root and showed System early | Back, System, without revisiting Appearance | Passed | Passed |
| Messages dismissed the menu instead of opening Archived | Reopen menu, Archived, Done | Unconfirmed | Passed |

All eight fresh replies selected the expected remaining actions. Seven
executions verified every step. In the eighth the archive still appeared
open six seconds after Done. Tandem stopped without pressing again. Both
unchanged Messages plans passed in fresh tabs with a longer observation
window. Both final checks took under 150 ms, so the cause of the earlier
failure remains unknown. These two replays are marked `repair.source =
"replay"` and excluded from the first-attempt count.

The [scorer](eval/recovery.py) checks each observed transition against a
predefined route, including the detour. The [ten records](eval/replays/recovery.jsonl)
come from the local lab adapters in `~/.local/state/tandem/recovery`.
They include the timeout. Four short scenarios cannot rank the planners
or establish safe recovery from an irreversible action.

```sh
.venv/bin/python -m tandem.eval.recovery
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_recovery.py tests/test_tandem_traces.py
```
