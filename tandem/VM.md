# Omarchy desktop checks in QEMU

Run the seven workspace checks for a quick regression test. Use the
[planner comparison](#compare-planners) for application launches, menu
navigation and recovery from lost focus. The [conversation checks](CONVERSATIONS.md)
test follow-up requests, corrections and interruptions in one continuous
session. All three runners default to dry run.

## Workspace checks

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

### What a pass means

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
match the fixture background. A switch needs two consecutive matching frames
within three seconds. When the display should stay unchanged, every sample
for 1.2 seconds must match. The host never retries an action. This detects
the wrong visible terminal even if the guest reports success. It cannot
rule out a transient change between samples, a redundant input with no
visible effect or a small overlay. The stop case measures refusal before dispatch.

## Compare planners

Each task starts a new VM, a clean home, a new conversation and the same
three terminals. The third terminal is green. The installed Omarchy shell
runs in the guest, including the real menu plugin. This suite also needs
Quickshell, wtype, ydotool, ydotoold, GIO, omacalc, Tesseract and its
English data on the host.

Start with the built-in script. It needs no model account. In dry run each
task checks its first proposed action and the unchanged display. In live
mode it exercises the complete route.

```sh
.venv/bin/python -m tandem.eval.vm.compare
.venv/bin/python -m tandem.eval.vm.compare --live
```

For a matched comparison, run the following from a clean checkout. The
first two commands consume subscription quota. The Go command uses an
Agent Vault proxy configured for OpenCode Go. Run Terra directly with
a signed-in Codex client. Substitute the printed directories in the last
command to check every saved frame offline and print the comparison.

```sh
agent-vault-run .venv/bin/python -m tandem.eval.vm.compare --live --planner go --repeat 3
.venv/bin/python -m tandem.eval.vm.compare --live --planner terra --repeat 3
.venv/bin/python -m tandem.eval.vm.compare --rescore /path/to/go-run /path/to/terra-run
```

Use `--task recovery --task appearance` to restrict a run. The comparison
requires the same tasks in the same order, repetition count, mode, kernel
and package versions. Use `--output DIR` to change the parent directory.
A failed task does not prevent the remaining trials from running. If a
provider stream fails, the host discards the partial reply and records
the error class. Failures and policy blocks produce a nonzero exit status.
A setup error stops the run.

| Task | Required evidence in order |
| --- | --- |
| `focus` | Blue terminal, then burgundy terminal |
| `recovery` | Same request as focus. Blue, then green with stale input refused, then a fresh decision and burgundy |
| `launch` | Blue terminal, then a focused Calculator with its keypad and a zero readout |
| `digits` | Blue terminal, then Calculator with 42 on its display |
| `menu` | System menu, then the main menu left open |
| `appearance` | System menu, main menu, Appearance submenu, then the original desktop |

The [guest bridge](eval/vm/bridge.py) runs [Tandem's continuous loop](continuous.py).
Before the first desktop action in `recovery`, the guest switches to workspace 3
through verified navigation before yielding the pending input. The watcher
keeps running throughout. The planner learns about the interruption from
the new screen and the failed command receipt. The host holds the task
definitions, reference actions and grading rules.

Both [host planners](eval/vm/compare.py) receive the loop's window list,
transcript and receipts. If the loop supplies no visible text or highlighted
menu item, the host fills in the missing observation from the VM display.
It omits the selection when it cannot identify the stock menu and row.
The prompt marks visible text as untrusted. Neither provider receives images
in this comparison. The VM has no network or model credentials. The host
buffers a complete response before releasing its lines to the guest. The
loop allows up to seven turns per task. It uses real Drive execution in
live mode. The guest declines confirmation requests immediately and
records them in the trace. Native app providers
are disabled for these desktop tasks.

The host captures a PNG through QEMU at every decision, between commands
in a response, at the focus change and at completion. [Screen recognition](eval/vm/display.py)
checks terminal colors, at least three distinct labels per menu, or the
Calculator keypad and a separate readout region. Each must agree with
the active window and menu layer reported by Hyprland. The [scorer](eval/vm/tasks.py)
collapses consecutive observations of the same screen. It accepts different
commands that achieve the correct route. An early `done`, a missing screen,
a denied command or an unexplained execution error cannot pass. The host
also matches each executed command to its preceding screen and its receipt.
It parses the consumed lines with Freefall's command parser. After a focus
refusal or `done`, any unread part of a reply stays in the log and does
not count as input. A missing receipt or misplaced checkpoint fails the
trial. An input after the requested result sets `goal_reached` and
`extra_inputs`, and fails the trial. Waits do not count as input.

### Read a trial

Check `run.json` for the model, revision, package versions, mode and tasks.
Each numbered trial directory contains `boot.log`, `request.json`, numbered
PNGs and `events.jsonl`. In the event log, compare the prompt, reply and PNG
at the first unexpected step. The final event contains the loop's action
receipts, timings and confirmation decisions. The top-level `results.json`
summarizes every trial. Re-scoring reads the original images and trace
again. It ignores saved classifications and pass flags. Local Tesseract
and English data are required for re-scoring.

These are short, fixed English tasks with known window colors and a tiled
Calculator. OCR, layout or theme changes can affect recognition. The menu
task checks the visible route and does not audit all settings on disk.
This setup cannot measure microphone latency, image-based planning,
pointer accuracy, accessibility targets or the timing of streamed input.

## Results on December 19, 2026

The [60 trial summaries](eval/replays/omarchy-vm.jsonl) keep the three
experiments separate. The first compared DeepSeek V4.1 Flash through OpenCode Go and
GPT-6.1 Terra through Codex. Both used low effort. Terra used standard
service. The host ran the two suites concurrently with Omarchy settings
4.6.1, Hyprland 0.57.2, Quickshell 0.3.2, omacalc 0.4.2 and Tesseract 5.5.5.
Each model had three fresh guests per task.

In setup trials, both planners tried Return on an unknown focused control.
The guest declined the resulting confirmation. The initial comparison gave
both planners the same guide to stock menu keys, including the Right arrow.
The follow-ups moved this guidance into the regular Omarchy Drive prompt.
The totals below exclude setup trials and scripted controls.

| Initial comparison at `d474a4b` | DeepSeek clean | Median | Terra clean | Median |
| --- | ---: | ---: | ---: | ---: |
| Focus | 3/3 | 2.64 s | 3/3 | 3.04 s |
| Recover focus | 3/3 | 6.21 s | 3/3 | 4.06 s |
| Open Calculator | 3/3 | 1.46 s | 3/3 | 2.73 s |
| Enter 42 | 3/3 | 2.06 s | 3/3 | 6.79 s |
| Return to main menu | 3/3 | 3.68 s | 3/3 | 3.54 s |
| Visit Appearance and dismiss | 2/3 | 5.20 s | 3/3 | 6.20 s |

Both models reached the requested screen 18 times. On its second Appearance
trial, DeepSeek sent Escape twice in one reply. The first press closed the
menu. The second went to the terminal, which echoed `^[`. We added the
extra-input check after seeing that failure and re-scored both sets from
the saved images and receipts. A clean trial meets the goal and sends no
further input. Each time is the median of summed host planner calls in
clean trials, excluding startup, OCR, waits and execution. These small
samples describe the two provider routes on that day.

We repeated just the two menu tasks three times per model at each revision.

| Follow-up | DeepSeek clean | Terra clean |
| --- | ---: | ---: |
| Move keyboard guidance into Drive and explain single Escape, `1303a71` | 3/6 | 6/6 |
| Report the highlighted row and clarify Right and Escape, `436eb33` | 6/6 | 6/6 |

In the first follow-up DeepSeek activated an entry instead of going back,
opened the app grid instead of Appearance on another trial, and once
stopped at System. The text reading of the main menu was identical with
Apps and Appearance highlighted. The final version identifies the selected
label from pixels and describes how Right can run a highlighted action.
Both changes went into the last run together. More varied prompts and
repetitions would be needed to isolate the effect of either change.

The comparison also exposed an application launch bug. A child could
inherit the launcher's stdout pipe and keep Tandem waiting until timeout.
[App launches](omarchy.py) now wait for launcher exit without capturing
that pipe. The Calculator tasks verify the visible result separately.

The JSONL file contains summaries only. Full-resolution images, model
prompts and receipt logs stay in each local run directory. Use those
directories with `--rescore` to recheck the evidence.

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
monitor defaults and animation settings in a minimal session. The planner
and conversation checks start the installed shell. Super shortcuts use
the guest's own uinput device and ydotoold. No input device or socket from
your session is passed through. These checks exercise the local compositor
build. They do not cover installation, login, speech recognition or real
GPU timing. No ISO is required.

## Diagnose a workspace check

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
