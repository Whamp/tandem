# What stock Freefall can do on Omarchy

On 2026-12-16, Freefall at `4ddb9ab` pressed a named button in a browser
and a native app on XWayland. **The app shortcut check remains open.**
The Linux client refused Ctrl+K before any keys reached the focused app.
Changing the model cannot fix that.

## What reached the planner

The test used a separate workspace on `desktop` with Omarchy 4.6.1-1,
Hyprland 0.57.2-12.1 and xdg-desktop-portal-hyprland 1.5.0-2.
`miller` ran 4.5.0-3 and its session was locked. I left it locked.
Neither [Omarchy agent command](DESIGN.md#omarchy-is-the-only-desktop-target)
was installed on `desktop`. Of 256 live Hyprland bindings, 247 had descriptions.
The separate Chrome shortcut list contained 74 entries.

Freefall ran in Private mode bound to each test process. I recorded the
numbered controls at the input to its local scripted planner. No model or
external service received the frames. These are examples from that run.

| Window | Planner input | Result |
| --- | --- | --- |
| GTK 3 fixture | `#1 field "Name"`, `#2 button "Press me"` | Password omitted. XWayland press changed the fixture JSON count from 0 to 1. |
| Chromium 159 | `#1 button "Press me"` | Visible on Wayland and XWayland. Background press on XWayland failed. |
| Electron 43 test app | `#5 button "Press me"` | Visible on Wayland. Existing user apps were left running unchanged. |
| Falkon 26.08.3 | `#11` and `#12` both said `button "Press me"` | One XWayland press on #12. A fresh planner request showed `Pressed 1`. |

Chromium and Electron used fresh profiles with
`--ozone-platform=wayland --force-renderer-accessibility`. The Hyprland
window picker shared each selected window with Freefall through PipeWire.
This establishes that a text-only picker could receive real choices.
It says nothing about which choice a model would make.

## Where input stopped

- **Wayland stop control.** After registering the test client as
  `ai.freefall.app`, the portal returned no keys for the stop shortcut.
  [Hyprland's portal](https://github.com/hyprwm/xdg-desktop-portal-hyprland/blob/v1.5.0/src/portals/GlobalShortcuts.cpp#L119-L122)
  sets `trigger_description` to an empty string.
  [Freefall](../clients/linux/src/monitor.rs) correctly refused to act.
  The session also lacked the RemoteDesktop portal.
- **XWayland stop control.** With the GTK fixture focused, pressing Escape
  twice during a wait stopped the task before the queued press. The counter
  stayed at zero. This checks the stop control only while XWayland has focus.
- **App shortcut.** I loaded the same page in a separate Qt WebEngine window.
  It stayed at `Pressed 1` when Freefall tried Ctrl+K. Sending Ctrl+K directly
  to that focused window changed the label to `Shortcut received`.
  [Background mode](../clients/linux/src/input.rs) accepts element actions only.
  [The client](../clients/core/src/runner.rs) refuses Drive mode because it has
  no consent flow. Guide and dry run send no input.
- **Chromium button.** The accessibility bus returned two empty action names
  from `GetActions` and `press` from `GetName(0)` for the same object.
  [Freefall](../clients/linux/src/atspi_dbus.rs) checks the former and refused
  the press. A narrow follow-up could read individual names when blank and
  still require an allowed action. Never assume action zero means press.

## Repeating the check

Build with `cargo build --locked --manifest-path clients/Cargo.toml -p freefall-linux --features pipewire`.
Use the [GTK fixture](../clients/linux/fixtures/gtk_fixture.py) and a local
HTML page with a button that increments a visible counter. For XWayland, start
only the test apps and client with `WAYLAND_DISPLAY` unset and
`XDG_SESSION_TYPE=x11`. Use `GDK_BACKEND=x11` for GTK and
`QT_QPA_PLATFORM=xcb QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1` for Falkon with
`QTWEBENGINE_CHROMIUM_FLAGS=--force-renderer-accessibility`.

Run a loopback brain with `freefall serve --provider fake:m0 --decider local`
and `FREEFALL_FAKE_SCRIPT_FILE` pointing to a temporary reply file. Start with
`done "observed"`. Run the Linux client with `--private pid:<PID> --mode dry-run`.
Inspect the numbered lines in the messages passed to `FakeProvider.stream`
with a debugger or a temporary log. Check focus, PID and button number before a live
Background run. Use a second reply containing only `done`, separated by a
line containing `---`. Check the counter independently after the run.

**Why the second reply matters.** On the first GTK run, Freefall reported
no visible change after a successful press. Its [scripted provider](../src/freefall/providers/fake.py)
reuses the last reply on every replan. A one-reply script pressed the test
button six times. The fresh run with a second reply pressed once. This
changed the experiment only. Production retries still need to check fresh state.

The separate [Xvfb test](../clients/linux/scripts/e2e.sh) passed with
`FREEFALL_PYTHON` set to the project interpreter. On this Arch installation
the private bus could not start the accessibility registry automatically.
I started `/usr/lib/at-spi2-registryd` inside that bus after the accessibility
launcher and before the two fixtures. No changes to the upstream test were needed.

## Next decision

Keep the shortcut check open. To pass it, Freefall needs a consented way to
send keys to the intended window with a working stop control. If the first
version only needs named controls, explicitly narrow the scope before moving
to model evaluations. Keep the picker separate from input and consent.
