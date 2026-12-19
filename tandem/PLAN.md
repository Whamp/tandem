# Tandem plan

Each milestone answers one question. Stop if the answer is no. The pass criteria below
are targets. Each results page gives the measurements.

## Done

- Local fork at upstream `4ddb9ab`, with no publishing remote.
- Built Freefall on Omarchy. On 2026-12-16, 4,356 Python tests passed and
  44 skipped. All 108 Rust checks for Linux, client core and protocol passed,
  including the isolated Xvfb run.

## Milestone 0: what can Freefall see and do on Omarchy?

[Results on stable Omarchy](MILESTONE-0.md). Stock Freefall read named controls
and pressed a button in a browser and a native app on XWayland. Keyboard
execution is tracked separately.

- [x] Check for the [Omarchy agent commands](DESIGN.md#omarchy-is-the-only-desktop-target)
      on stable. Record which controls they can expose if available. Keep the
      user's desktop distinct from an agent workspace.
- [x] Inventory live desktop bindings and app shortcuts separately.
- [x] Find out how to make Chromium and one Electron app expose their controls.
- [x] Build the Linux client and share one window through the Hyprland portal.
- [x] Confirm that the list of controls reaches the planner.
- [x] Press one harmless button each in a browser page and a native app.

## Keyboard execution (separate)

- [ ] Verify the active app and the effect of a harmless shortcut through Freefall.
      The Linux client needs a consent flow and a working stop control.
      Selecting a shortcut in an offline test does not send it.

## Milestone 1: which steps benefit from a decision model?

[Initial results](MILESTONE-1.md), [follow-up experiments](SELECTION.md),
[Omarchy replays](REPLAYS.md) and [application workflows](APPS.md).
Keep exact matching as the reference. The picker stays outside Freefall.

Replay saved cases without driving the desktop or changing the planner loop.
Keep automated tests offline. Run hosted comparisons as separate experiments
using synthetic or public examples. The vision study uses generated panels.
Keep real screenshots, private labels and text to type off hosted services.

- [x] Start with about 300 cases. Label the correct option or "none of these".
      Separate desktop bindings, focused app shortcuts and visible controls.
      Include paraphrases, similar actions, duplicate labels, focus changes and
      absent targets. Hold out entire tasks so rewordings stay together.
- [x] Measure how often the correct option makes the shortlist. Compare known
      shortcuts and text matching with the same baseline plus a model for
      unresolved cases. Give each model the same candidates. Include the planner
      as a reference. Report results both overall and on the unresolved cases.
- [x] Start with [hosted open models](DECISIONS.md). Compare Elephant, Bison
      and Joey on the same cases. Verify option probabilities and abstention on
      a few synthetic examples first. Keep the picker separate from the safety
      decider. No GPU setup is needed to run this comparison.
- [x] Tune a threshold for each model on separate examples. On held-out tasks,
      report accepted, wrong and deferred counts, error among accepted picks,
      and uncertainty. Expand the sample if the error estimate is too imprecise.
- [x] Measure median and 95th percentile time from request to usable choice,
      including network time. Separate cold starts. Record model version,
      quantization, peak memory where measurable, and cost per correct pick.
- [x] Replay multi-step plans, corrections, interruptions and blocked actions.
- [x] Verify effects on independent app workflows, including selection changes.
- [x] Separate selection from outcome verification. Continue the latter in milestone 2.

**Proposed targets:** at most 2% wrong among accepted picks, at least 20 percentage
points more steps handled overall than shortcuts and text matching at that error
rate, and 95% of picks under 300 ms.
**If not:** use shortcuts and text matching, or stop.

## Milestone 2: can we verify each action before continuing?

[Live checks and model comparisons](MILESTONE-2.md). Keep the picker out
of the planner. [Persistent sessions](SESSIONS.md) now test planner-written expectations.
[Subscription planner results](PLANNERS.md) cover DeepSeek 1214 and Terra at low effort.

- [x] Require the expected change in the intended window before the next press.
      Check wrong destinations, unchanged screens and ambiguous observations.
- [x] Compare exact checks and hosted models on saved observations. Test whether
      they wait for completion when a task is still running.
- [x] Have the planner specify the expected result before acting. Measure time
      to confirmation in a persistent session and test recovery for a missing button.
- [ ] Test recovery on unseen apps when evidence is missing.
      Include manual corrections and changes of focus. Never repeat an action
      just because its result is unknown.

## Milestone 3: is the whole thing better?

- [ ] Compare stock Freefall and verified steps on the same 10 multi-screen
      tasks, several times each. Measure planner calls, completion, elapsed time,
      wrong actions and false confirmations.
- [ ] Reconsider a dry-run picker only if target selection still limits success.
      Keep the safety gate, executor, confirmations and stop control unchanged.

**Target:** at least 30% fewer planner calls, shorter total time and no more
wrong actions or false confirmations.

## Scope and open decisions

| Decision | Recommendation |
| --- | --- |
| Desktop | Omarchy only. Start on a Hyprland/Omarchy desktop. |
| Model and hosting | Use hosted models for offline comparisons. Defer local deployment. |
| Publishing | Published as a public repository at [Whamp/tandem](https://github.com/Whamp/tandem). |
