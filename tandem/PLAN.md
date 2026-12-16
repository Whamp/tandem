# Tandem plan

Each milestone answers one question. Stop if the answer is no. The numbers are
proposed starting points, not measurements.

## Done

- Local fork at upstream `4ddb9ab`, with no publishing remote.
- Built Freefall on Omarchy. On 2026-12-16, 4,356 Python tests passed and
  44 skipped. All 108 Rust checks for Linux, client core and protocol passed,
  including the isolated Xvfb run.

## Milestone 0: what can Freefall see and do on Omarchy?

[Results on stable Omarchy](MILESTONE-0.md) · Partial pass. The browser and
native button checks passed on XWayland. The app shortcut remains blocked.
Use stock Freefall for this milestone.

- [x] Check for the [Omarchy agent commands](DESIGN.md#omarchy-is-the-only-desktop-target)
      on stable. Record which controls they can expose if available. Keep the
      user's desktop distinct from an agent workspace.
- [x] Inventory live desktop bindings and app shortcuts separately.
- [ ] Verify the active app and the effect of one harmless shortcut through Freefall.
- [x] Find out how to make Chromium and one Electron app expose their controls.
- [x] Build the Linux client and share one window through the Hyprland portal.
- [x] Confirm that the list of controls reaches the planner.
- [x] Press one harmless button each in a browser page and a native app.

**Pass:** verify a shortcut in the intended window. One browser page and one
native app give a named list of controls, and one press works in each.
**If not:** identify the missing Omarchy capability (observation, focus or
input) before deciding what to add. Keep the desktop target fixed.

## Milestone 1: which steps benefit from a decision model?

Replay saved cases without driving the desktop or changing the planner loop.
Keep automated tests offline. Run hosted comparisons as separate experiments
using only synthetic or public examples. Send the target and options, with no
screenshots, private labels or text to type.

- [ ] Start with about 300 cases. Label the correct option or "none of these".
      Separate desktop bindings, focused app shortcuts and visible controls.
      Include paraphrases, similar actions, duplicate labels, focus changes and
      absent targets. Hold out entire tasks so rewordings stay together.
- [ ] Measure how often the correct option makes the shortlist. Compare known
      shortcuts and text matching with the same baseline plus a model for
      unresolved cases. Give each model the same candidates. Include the planner
      as a reference. Report results both overall and on the unresolved cases.
- [ ] Start with [hosted open models](DECISIONS.md). Compare Elephant, Bison
      and Joey on the same cases. Verify option probabilities and abstention on
      a few synthetic examples first. Keep the picker separate from the safety
      decider. No GPU setup is needed to run this comparison.
- [ ] Tune a threshold for each model on separate examples. On held-out tasks,
      report accepted, wrong and deferred counts, error among accepted picks,
      and uncertainty. Expand the sample if the error estimate is too imprecise.
- [ ] Measure median and 95th percentile time from request to usable choice,
      including network time. Separate cold starts. Record model version,
      quantization, peak memory where measurable, and cost per correct pick.

**Proposed targets:** at most 2% wrong among accepted picks, at least 20 percentage
points more steps handled overall than shortcuts and text matching at that error
rate, and 95% of picks under 300 ms.
**If not:** use shortcuts and text matching, or stop.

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

## Scope and open decisions

| Decision | Recommendation |
| --- | --- |
| Desktop | Omarchy only. Start on `desktop`. |
| Model and hosting | Try an API first. Choose after measuring it against shortcuts and matching. Recheck the winner if served locally. |
| Publishing | Stay local until milestone 1 passes. A GitHub fork of a public repository is public. |
