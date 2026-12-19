"""Translate Freefall's approved commands to focused Linux input on Omarchy."""

import asyncio
import configparser
import json
from pathlib import Path

from freefall.commands import Command, Rejected
from freefall.safety.killswitch import KillSwitch
from tandem.intent import TARGETS
from tandem.omarchy import Destination, command, cua, destination, launch_app
from tandem.screen import Snapshot, accessible, active_window, controls


def pressed_keys(cmd: Command | Rejected | None) -> tuple[str, ...]:
    """Use Freefall's normalized key names regardless of spelling in the reply."""
    return tuple(cmd.args["keys"]) if isinstance(cmd, Command) and cmd.verb == "press" else ()


def changes_focus(cmd: Command) -> bool:
    """These actions need a fresh view before the planner can act again."""
    return cmd.verb == "open" or pressed_keys(cmd) in {
        ("escape",),
        ("control", "l"),
        ("cmd", "escape"),
        ("cmd", "space"),
        ("option", "tab"),
    }


def records_action(cmd: Command) -> bool:
    """Whether the continuous loop sends this command to the gate for a receipt."""
    return cmd.verb not in {"done", "say", "wait", "inspect", "task", "note", "mark", "highlight", "el_point"}


async def check_window(view: Snapshot, stop: KillSwitch):
    window = await active_window()
    if stop.stopped or any(view.window[k] != window[k] for k in ("pid", "address", "at", "size")):
        raise RuntimeError("Stopped or focus changed")


def installed_apps() -> dict[str, Path]:
    """Resolve names from the local launchers, never model-supplied executable paths."""
    entries = {}
    for root in (Path("/usr/share/applications"), Path.home() / ".local/share/applications"):
        for path in root.glob("*.desktop"):
            entry = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                entry.read(path)
                app = entry["Desktop Entry"]
                if (
                    app.get("Type") == "Application"
                    and app.get("Name")
                    and not app.getboolean("Hidden", False)
                    and not app.getboolean("NoDisplay", False)
                ):
                    entries[app["Name"].casefold()] = path
            except (configparser.Error, KeyError, ValueError):
                continue
    return entries


async def open_target(name, names, windows, stop):
    label = names.get(name.casefold(), name)
    if label in TARGETS:
        target = destination(label)
    else:
        matches = [
            w
            for w in windows
            if name.casefold() in (w["title"].casefold(), w["class"].casefold(), "window " + w["address"])
        ]
        if not matches:
            path = installed_apps().get(name.casefold())
            if path and not stop.stopped:
                await launch_app("gio", "launch", str(path))
                return
        if len(matches) != 1:
            raise ValueError("No unique app or window")
        target = Destination(name, address=matches[0]["address"])
    await target.activate(stop)
    return target


def key_command(keys):
    # wtype assigns a temporary keymap. Hyprland matched the first virtual
    # code as Escape for both Super+Space and Super+Escape. Send physical
    # codes for compositor shortcuts so the user's own bindings decide.
    if any(key in {"cmd", "super", "rightcmd"} for key in keys[:-1]):
        chord = [hold_commands(key, "left") for key in keys]
        return ["ydotool", "key", "-d", "0", *(down[1] for down, _ in chord), *(up[1] for _, up in reversed(chord))]
    modifiers = {"control": "ctrl", "cmd": "logo", "super": "logo", "option": "alt", "shift": "shift"}
    aliases = {
        "return": "Return",
        "+": "plus",
        "-": "minus",
        "=": "equal",
        "escape": "Escape",
        "space": "space",
        "delete": "BackSpace",
        "cmd": "Super_L",
        "option": "Alt_L",
        "shift": "Shift_L",
        "control": "Control_L",
        "rightcmd": "Super_R",
        "rightoption": "Alt_R",
        "rightshift": "Shift_R",
        "rightcontrol": "Control_R",
        "[": "bracketleft",
        "]": "bracketright",
        "/": "slash",
        ".": "period",
        ",": "comma",
        ";": "semicolon",
        "'": "apostrophe",
        "\\": "backslash",
        "`": "grave",
        "capslock": "Caps_Lock",
        "help": "Help",
        "volumeup": "XF86AudioRaiseVolume",
        "volumedown": "XF86AudioLowerVolume",
        "mute": "XF86AudioMute",
        "pageup": "Page_Up",
        "pagedown": "Page_Down",
        "left": "Left",
        "right": "Right",
        "up": "Up",
        "down": "Down",
        "tab": "Tab",
        "forwarddelete": "Delete",
        "home": "Home",
        "end": "End",
    }
    result = ["wtype"]
    for mod in keys[:-1]:
        result.extend(["-M", modifiers[mod.removeprefix("right")]])
    key = keys[-1]
    result.extend(["-k", aliases.get(key, key.upper() if key.startswith("f") and key[1:].isdigit() else key)])
    for mod in reversed(keys[:-1]):
        result.extend(["-m", modifiers[mod.removeprefix("right")]])
    return result


def wheel_ticks(pixels):
    if pixels == 0:
        return 0
    return (1 if pixels > 0 else -1) * max(1, round(abs(pixels) / 100))


def hold_commands(key, button):
    if key == "mouse":
        index = {"left": 0, "right": 1, "middle": 2}[button]
        return ("click", hex(0x40 + index)), ("click", hex(0x80 + index))
    from evdev import ecodes

    linux = {
        "control": "LEFTCTRL",
        "cmd": "LEFTMETA",
        "super": "LEFTMETA",
        "shift": "LEFTSHIFT",
        "option": "LEFTALT",
        "return": "ENTER",
        "escape": "ESC",
        "forwarddelete": "DELETE",
        "delete": "BACKSPACE",
        "rightcmd": "RIGHTMETA",
        "rightoption": "RIGHTALT",
        "rightcontrol": "RIGHTCTRL",
        "+": "KPPLUS",
        "-": "MINUS",
        "=": "EQUAL",
        "[": "LEFTBRACE",
        "]": "RIGHTBRACE",
        "/": "SLASH",
        ".": "DOT",
        ",": "COMMA",
        ";": "SEMICOLON",
        "'": "APOSTROPHE",
        "\\": "BACKSLASH",
        "`": "GRAVE",
    }
    code = ecodes.ecodes.get("KEY_" + linux.get(key, key.upper()))
    if code is None:
        raise ValueError(f"Unknown Linux key {key}")
    return ("key", f"{code}:1"), ("key", f"{code}:0")


class HeldInputs:
    """Only release inputs pressed by this Freefall request, including on cancellation."""

    def __init__(self):
        self.releases = {}

    async def hold(self, key, button="left"):
        if key in self.releases:
            raise ValueError(f"Already holding {key}")
        down, up = hold_commands(key, button)
        self.releases[key] = up
        await command("ydotool", *down)

    async def release(self, key="all"):
        for name in reversed(list(self.releases)):
            if key in ("all", name):
                await command("ydotool", *self.releases[name])
                del self.releases[name]


async def move_pointer(x, y):
    await command("hyprctl", "dispatch", f"hl.dsp.cursor.move({{ x = {x}, y = {y} }})")


async def drive_input(cmd: Command, view: Snapshot, stop: KillSwitch, held: HeldInputs):
    a = cmd.args
    if cmd.verb == "type":
        await command("wtype", "--", a["text"])
    elif cmd.verb == "press":
        await command(*key_command(a["keys"]))
    elif cmd.verb == "hold":
        await held.hold(a["key"], a.get("button", "left"))
    elif cmd.verb in ("move", "click", "double", "scroll", "drag"):
        x, y = view.position(a["x1"], a["y1"]) if cmd.verb == "drag" else view.position(a["x"], a["y"])
        await move_pointer(x, y)
        if cmd.verb == "move":
            return
        await asyncio.sleep(0.05)
        pos = json.loads(await command("hyprctl", "-j", "cursorpos"))
        if abs(pos["x"] - x) > 2 or abs(pos["y"] - y) > 2:
            raise RuntimeError("Pointer moved")
        await check_window(view, stop)
        if cmd.verb == "drag":
            end_x, end_y = view.position(a["x2"], a["y2"])
            try:
                await held.hold("mouse")
                for step in range(1, 9):
                    await asyncio.sleep(0.02)
                    await check_window(view, stop)
                    await move_pointer(round(x + (end_x - x) * step / 8), round(y + (end_y - y) * step / 8))
            finally:
                await held.release("mouse")
        elif cmd.verb == "scroll":
            await command("ydotool", "mousemove", "-w", "--", str(wheel_ticks(a["dx"])), str(-wheel_ticks(a["dy"])))
        else:
            button = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}[a.get("button", "left")]
            await command("ydotool", "click", "-r", str(a.get("count", 2)), button)
    else:
        raise ValueError(f"Unsupported Omarchy input: {cmd.verb}")


async def execute_input(cmd: Command, view: Snapshot, stop: KillSwitch, mode: str, names, windows, held: HeldInputs):
    if cmd.verb == "release" and mode == "drive":
        await held.release(cmd.args["key"])
        return
    if mode == "dry-run" or stop.stopped:
        raise RuntimeError("Input disabled")
    await check_window(view, stop)
    if cmd.verb == "open":
        return await open_target(cmd.args["text"], names, windows, stop)
    elif cmd.verb in ("el_press", "el_type", "el_focus"):
        n = cmd.args["el"]
        if cmd.args["table"] != view.table.table or n not in view.tokens:
            raise RuntimeError("stale_target")
        el = cmd.args["element"]
        if (
            cmd.verb == "el_press"
            and mode == "drive"
            and not cmd.args.get("ax_only")
            and el["role"] in {"menu item", "check menu item", "radio menu item"}
        ):
            # Chromium exposes menu items as "select", which Cua cannot click
            # reliably. Confirm the menu is still open before one pointer press.
            current, _ = controls(view.window, view.frame, await accessible(view.window))
            if current.get(n) != el:
                raise RuntimeError("stale_target")
            await check_window(view, stop)
            x, y = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
            click = Command("click", {"x": x, "y": y, "count": 1}, cmd.raw)
            return await drive_input(click, view, stop, held)
        args = {"element_token": view.tokens[n]}
        tool = "click"
        if cmd.verb == "el_type":
            tool = "set_value"
            args["value"] = cmd.args["text"]
        elif cmd.verb == "el_focus" and cmd.args["element"]["role"] not in ("entry", "text", "combo box"):
            raise ValueError("Cannot focus this control without activating it")
        result = await cua("run_steps", view.window["pid"], view.window["address"], steps=[dict(tool=tool, args=args)])
        if not result.get("ok"):
            raise RuntimeError("Cua refused the control")
    elif mode == "drive":
        await drive_input(cmd, view, stop, held)
    else:
        raise ValueError("Keyboard and pointer require Drive consent")
