# Tandem plan

Each milestone answers one question. Stop if the answer is no. The numbers are
proposed starting points, not measurements.

## Done

- Local fork at upstream `4ddb9ab`, with no publishing remote.
- Upstream Python tests run on `desktop`. In a sandbox, all passed or were skipped
  except one, which is caused by the sandbox: its test file passes outside it.
- The Rust and macOS tests have not been run.

## Milestone 0: can it see and act on this machine?

No picker work. Use Freefall as it is.

- [ ] Find out how to make Chromium and one Electron app expose their controls.
- [ ] Build the Linux client and share one window through the Hyprland portal.
- [ ] Confirm that the list of controls reaches the planner.
- [ ] Press one harmless button in a test window.

**Pass:** one browser page and one native app give a named list of controls, and one
press works in each.
**If not:** choose between adding a Hyprland input method (Opensky uses `grim`,
`wtype` and `wlrctl`) and using another platform.

## Milestone 1: does the small model beat text matching?

Offline only. No changes to the planner loop.

- [ ] Collect about 300 cases: a list of controls, an instruction and the right answer.
      Include rewordings, duplicate names and controls that are not there. Use
      invented or public pages, not private screens.
- [ ] Compare text matching, the small model, and the planner choosing from the list.
- [ ] Measure how often the right control is in the shortlist at all.

**Pass:** at most 2% wrong among the picks it accepts, at least 20 points more steps
handled than text matching at that error rate, and 95% of picks under 300 ms.
**If not:** use text matching for `pick`, or stop.

## Milestone 2: does `pick` work in a dry run?

- [ ] Add the `pick` step, modelled on `point`.
- [ ] Go back to the planner on low confidence, "none of these" or a timeout.
- [ ] Test: a wrong or unsure pick never sends input, and a confident pick of Send or
      Delete still asks for confirmation.

**Pass:** those tests pass, and upstream's tests still pass.

## Milestone 3: is the whole thing better?

- [ ] Run the same 10 multi-screen tasks with and without `pick`, several times each.
- [ ] Compare planner calls, total time, success and wrong actions.

**Pass:** at least 30% fewer planner calls, shorter total time, and no more wrong
actions.

## Decisions for Will

| Decision | Recommendation |
| --- | --- |
| Target machine | `desktop` (Omarchy). The Fleet inventory lists no Mac, which is Freefall's main platform. |
| Where the small model runs | Try a 4B model on `trace-host` (RTX 3080 Ti), if it fits beside the services there. `gpu-host-24g` reported about 0.5 GiB of free GPU memory, and its server returned 404 for the completions endpoint. `laptop` was offline. |
| Publishing | Stay local until milestone 1 passes. A GitHub fork of a public repository is public. |
