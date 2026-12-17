# Milestone 2 · Multi-step workflows on Omarchy

See [recovery and trace collection](RECOVERY.md) for the follow-up and bucket settings.

On December 17, 2026, DeepSeek V4.1 Flash through OpenCode Go and GPT-6.1
Terra through Codex each completed four of five workflows on the first
attempt. We requested low effort on every call. Two fixes to the evaluation
let us finish the remaining workflow for each model using its original answer.

| Live workflow | Required observations in order | DeepSeek | Terra |
| --- | --- | --- | --- |
| Calendar from Dec 31, 2026 | Jan 1, 2027 → Dec 31, 2026 | Passed | Passed |
| Calendar from Jan 2, 2027 | Jan 1 → Jan 2 | Passed | Passed |
| Messages | Reachable archive link → archive dialog → inbox | Passed | Passed |
| Omarchy | Appearance → root → System | Passed | Passed after fixing menu names |
| T3 Code | Hide terminal → thread search → close search → restore original terminal | Passed after fixing screen reading | Passed |

These are ten saved plans and twelve ordinary execution attempts, plus two
deliberate faults. The ten successful runs cover 28 verified actions. The
second attempts are diagnostics on known cases. A fresh set of workflows
is needed to estimate reliability or compare the planners.

## How the loop works

The [runner](eval/workflows.py) gives the planner the goal, starting
properties, app vocabulary across screens and property formats. It asks for
one array of actions and predicted changes per workflow. The two Calendar
goals are identical. Only the initial date tells the planner which way to go.
The [expected route](eval/replays/workflows.json) stays out of the prompt.

The runner checks the plan format before sending input. Before each press,
the live state must match the last verified state, starting with the supplied
initial observation. Each press uses the same Freefall gate, executor and
stop control as the [one-step experiment](DESKTOP.md). The client waits for
new evidence. One specified property must change and every other measured
property must remain the same. Missing or contradictory evidence stops the
sequence. The runner never repeats the press. A separate scorer compares
the entire observed route to the task, including intermediate states.

We collected the plans first and executed them against matching live states.
The adapters used named actions, including Omarchy menu routes. They depend
on the desktop layout and are stored under `~/.local/state/tandem/multi`.
This experiment does not test automatic recovery, general control discovery,
keyboard delivery by Freefall or unmeasured side effects. Planning and action
timings in the [raw runs](eval/replays/workflow-runs.jsonl) are separate.
The repeated rows reuse the original planning time.

## What changed after observing failures

- **Messages.** During setup, Archived appeared in page text while its button
  was still off-screen. An attempted click failed. The live probe now checks
  that both navigation buttons can receive a click at their centers. The
  archive opens in a dialog on the same URL. We checked its heading text
  and reachable Done control, then checked the inbox controls again. No
  conversations were opened or messages sent.
- **T3.** The first DeepSeek run stopped after hiding the terminal. The image
  crop clipped the composer text, so the probe returned an empty reading.
  Widening the crop fixed it. The probe checked the terminal prompt, composer
  position and thread search label. It also checked the original shell's
  process ID, terminal device, working directory and absence of other attached
  shells under the T3 process. We closed only the empty test shell afterward.
  Both runs used the corrected crop for their successful attempts.
- **Omarchy.** Terra returned the exact actions but lowercased the menu
  predictions. The initial validator rejected the whole plan before input.
  We now compare predicted menu names without regard to case. Actions still
  require exact names. The probe required three identifying labels per menu.

For both planners we deliberately routed Back to System while Appearance
was open. The final destination appeared one step early. Both runs stopped
after the second action and issued no third press. [Offline tests](../tests/test_tandem_workflows.py)
also substitute a different shell, remove evidence and interrupt a sequence
between actions. We have only tested replacement of the shell offline.

## Reproduce

The default commands rescore the saved observations without network or input.

```sh
.venv/bin/python -m tandem.eval.workflows --model deepseek-v4.1-flash
.venv/bin/python -m tandem.eval.workflows --model gpt-6.1-terra
.venv/bin/python -m pytest -p no:cacheprovider tests/test_tandem_workflows.py
```

To collect new plans, append `--collect NEW_FILE` to a planner command.
Prefix the DeepSeek command with `agent-vault-run`. Collection explicitly
sets low effort and sends no desktop input.
