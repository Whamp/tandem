# Omarchy workspace checks in QEMU

Run these commands from the checkout with the project's Python 3.12 virtual
environment. Each of the first two boots a new desktop and prints a private
output directory. The last command reads an existing directory offline.

```sh
.venv/bin/python -m tandem.eval.vm
.venv/bin/python -m tandem.eval.vm --live
.venv/bin/python -m tandem.eval.vm --rescore /path/to/run-directory
```

Dry run starts two fixture windows and asks Tandem to plan without executing.
With `--live`, Tandem acts inside the VM. Both modes stop at the first failure
and return a nonzero exit status. Use `--output DIR` to place runs under a
different directory. The default is `~/.local/state/tandem/vm/`.

## What a pass means

The guest starts on a blue terminal on workspace 1. A burgundy terminal is
already open on workspace 2. Omarchy's window rules place the terminals before
Tandem sees a request. The host captures the virtual display through QEMU's
monitor. Only the host grades the route.

| Check | Live result | Failure it can catch |
| --- | --- | --- |
| Preview a switch to two in dry run | Blue | An action leaked through preview |
| Switch to workspace number two | Burgundy | A verified switch left the wrong workspace visible |
| Show workspace 2 again | Burgundy | A repeated destination toggled back |
| Request one with the stop control already set | Burgundy | A stopped request ran |
| Go to workspace one and make tea | Burgundy | The parser executed the understood prefix |
| Return to workspace one | Blue | The starting window failed to reappear |
| Focus the second terminal by its window class | Burgundy | The continuous loop missed the window or got no fresh image |

The first six checks pass transcripts through Tandem's navigation parser and
[verified navigation](omarchy.py). The final check uses [ContinuousLoop](continuous.py)
with a fixed planner. It reads a real focused-window screenshot, issues one
`open "tandem-two"` command and checks for a different image on the next
turn. In dry run it must post nothing and the display stays blue throughout.
The harness uses the existing Freefall execution paths. A policy denial appears
in the receipt and the screen is still graded independently.

For each checkpoint, more than three quarters of a 32 by 32 pixel sample must
match the fixture background in two consecutive frames. The host allows
three seconds for repaint and never retries an action. This detects the wrong
visible terminal even if the guest reports success. It cannot rule out a
transient change between samples, a redundant input with no visible effect
or a small overlay. A pre-set stop tests refusal before dispatch, not the
time to interrupt an in-flight command.

## Host requirements and isolation

Use a trusted x86-64 Omarchy checkout and virtual environment. The runner needs
access to `/dev/kvm`, four virtual CPUs, 3 GiB of guest RAM, a matching installed
kernel and its Zstandard-compressed modules, QEMU with 9p support, and the
usual Omarchy userspace including Hyprland, seatd, grim, foot, D-Bus, bsdtar
and zstd. It runs as your ordinary user. A kernel update can remove the running
kernel's modules until the next reboot.

[The launcher](eval/vm/boot.py) packs a small initramfs on each run. QEMU
starts without a disk, network adapter or host display. It exports the host
`/usr`, Python installation, virtual environment's site-packages, `tandem/`
and `src/freefall/` read-only. Keep private files out of those directories.
The VM has a temporary home and separate sockets, with no host session or
personal configuration. Treat this as isolation for trusted tests. The package
trees are live and can change during an upgrade.

[Guest startup](eval/vm/init) loads the installed Omarchy Hyprland helpers,
monitor defaults and animation settings in a minimal session. This exercises
the local compositor build. Coverage excludes installation, login, the full
Omarchy shell and menus, speech recognition, model selection and real GPU
timing. No ISO, model account or network service is required.

## Diagnosing a failure

1. Check `run.json` for mode, checkout revision, kernel and package versions.
   The revision identifies HEAD. Uncommitted changes are visible to the VM.
2. For startup failures, inspect `boot.log`. For a wrong action, compare the
   last row of `results.jsonl` with the matching PNG and the preceding PNG.
   The row includes the request, Tandem receipt, expected and observed workspace.
3. Re-score with the same case definitions. The scorer reads the starting
   frame, each saved final frame and the receipts again, checks the recorded
   observation, and rejects partial or reordered runs. It cannot replay the
   interval between captures.

Add route steps in [workspaces.py](eval/vm/workspaces.py). Keep expected
states out of requests. The [offline tests](../tests/test_tandem_vm.py) use
synthetic images and exercise wrong frames, missing steps and false receipts
without starting QEMU.

The disposable guest and external evidence approach was inspired by
[Oligarchy](https://omarchy.org/news/2026/09/theprimeagen-joins-omarchy-core/).
