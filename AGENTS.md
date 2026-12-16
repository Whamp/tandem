# Tandem: instructions for agents

Tandem is a private working fork of [Freefall](https://github.com/walidboulanouar/freefall).
It explores one idea from [localdive](https://github.com/EschatiaLabs/localdive).
A small model picks on-screen controls from a list and reports how sure it is.

**Status: milestone 0.** Read [the design](tandem/DESIGN.md) and
[the Omarchy results](tandem/MILESTONE-0.md) first. Stock Freefall cannot
send an app shortcut here. Resolve that step in [the plan](tandem/PLAN.md)
before starting the picker.

## Rules for the fork

- The base is upstream commit `4ddb9ab` (after v0.2.0). The `upstream` remote is
  fetch-only. There is no `origin`: nothing is published until ready.
- Keep the difference from upstream small. Put new code in new files. Hook into
  `src/freefall/brain/loop.py` in as few places as possible, because upstream
  changes that file often. Do not rename the `freefall` package.
- Take upstream changes on purpose, at a release tag, with the tests run before and
  after. Never merge automatically.
- Reimplement localdive's ideas. Do not paste its code: it is Apache-2.0 and this
  repository is MIT. If a copy is ever worth it, keep its license notice.

## Rules that must not weaken

- Every action goes through Freefall's safety gate, executor and stop control.
- The picker's confidence means "this is the control you named". It never means
  "this is safe". High confidence must not skip a confirmation.
- Dry run stays the default. Tests use no network and send no real input.

## Checks

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest -p no:cacheprovider
```

Upstream's own rules are in [CONTRIBUTING.md](CONTRIBUTING.md).
