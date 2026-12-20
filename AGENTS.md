# Tandem: instructions for agents

Tandem is a working fork of [Freefall](https://github.com/walidboulanouar/freefall)
published at [Whamp/tandem](https://github.com/Whamp/tandem).
It explores one idea from [localdive](https://github.com/EschatiaLabs/localdive).
A small model picks on-screen controls from a list and reports how sure it is.

**Status: continuous perception and execution prototype.** Start with [continuous loop](tandem/CONTINUOUS.md), [voice mode](tandem/VOICE.md), [recovery](tandem/RECOVERY.md), [live desktop results](tandem/DESKTOP.md), [subscription planners](tandem/PLANNERS.md), [persistent sessions](tandem/SESSIONS.md) and [action verification](tandem/MILESTONE-2.md). Read [the design](tandem/DESIGN.md) and
[the results](tandem/MILESTONE-1.md), including the [independent review and
follow-up](tandem/SELECTION.md), [Omarchy replays](tandem/REPLAYS.md) and
[real application workflows](tandem/APPS.md).
The evaluation stays outside the planner.
Keyboard execution is a separate [Omarchy issue](tandem/MILESTONE-0.md).

## Rules for the fork

- The base is upstream commit `4ddb9ab` (after v0.2.0). The `upstream` remote is
  fetch-only (`walidboulanouar/freefall`). `origin` points to `Whamp/tandem`.
- Keep the difference from upstream small. Put new code in new files. Hook into
  `src/freefall/brain/loop.py` in as few places as possible, because upstream
  changes that file often. Do not rename the `freefall` package.
- Take upstream changes on purpose, at a release tag, with the tests run before and
  after. Never merge automatically.
- Reimplement localdive's ideas. Do not paste its code: it is Apache-2.0 and this
  repository is MIT. If a copy is ever worth it, keep its license notice.

## Trust and execution rules

- Dry run stays the default when `--live` is omitted. Tests use no network and send no real input.
- Instant stop control (`KillSwitch`, voice "stop", `scripts/tandem off`) always interrupts immediately and releases held inputs.
- Live voice mode (`--live`) runs in direct Drive mode without modal confirmation dialogs by default. `--confirm`, `--background`, and `--ask-drive` stay available as opt-in guardrails, not mandatory friction.
- Do not design new features around defensive confirmation flows or treat safety popups as the primary UX.
- Keep upstream Freefall's `SafetyGate` intact for callers that opt into confirmations (`confirmations=True`).

## Checks

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest -p no:cacheprovider
```

Upstream's own rules are in [CONTRIBUTING.md](CONTRIBUTING.md).
