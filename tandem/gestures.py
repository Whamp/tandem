"""Summarize pointer gestures and shortcuts only during a visible demonstration."""

import asyncio
import json
from contextlib import ExitStack, closing, contextmanager
from time import monotonic

from tandem.omarchy import command


MODIFIERS = {side + mod for side in ("LEFT", "RIGHT") for mod in ("CTRL", "ALT", "SHIFT", "META")}


def shortcut(keys: set[str], key: str) -> str | None:
    mods = [name for name in ("CTRL", "ALT", "META", "SHIFT") if keys & {"LEFT" + name, "RIGHT" + name}]
    if key in MODIFIERS:
        return None
    if not keys.intersection({"LEFTCTRL", "RIGHTCTRL", "LEFTALT", "LEFTMETA", "RIGHTMETA"}) and key not in {
        "ESC",
        "ENTER",
        "TAB",
        "UP",
        "DOWN",
        "LEFT",
        "RIGHT",
        "PAGEUP",
        "PAGEDOWN",
        "HOME",
        "END",
    }:
        return None
    if "META" in mods and "ALT" in mods and key in ("X", "V"):
        return None
    return "+".join([*mods, key])


async def cursor():
    return json.loads(await command("hyprctl", "-j", "cursorpos"))


@contextmanager
def observe_gestures(events, changed):
    from evdev import InputDevice, ecodes as e, list_devices

    loop = asyncio.get_running_loop()
    buttons = {e.BTN_LEFT: "left", e.BTN_RIGHT: "right", e.BTN_MIDDLE: "middle"}
    keys: set[str] = set()
    pending = set()

    async def locate(event):
        try:
            event["cursor"] = await cursor()
        except (RuntimeError, OSError, ValueError):
            pass

    def emit(kind, **data):
        event = dict(t=monotonic(), kind=kind, **data)
        events.append(event)
        changed.set()
        if kind != "shortcut":
            task = loop.create_task(locate(event))
            pending.add(task)
            task.add_done_callback(pending.discard)

    def receive(dev):
        try:
            for item in dev.read():
                if item.type == e.EV_REL and item.code in (e.REL_WHEEL, e.REL_HWHEEL):
                    emit("scroll", axis="y" if item.code == e.REL_WHEEL else "x", ticks=item.value)
                if item.type != e.EV_KEY or item.value == 2:
                    continue
                if item.code in buttons:
                    emit("down" if item.value else "up", button=buttons[item.code])
                    continue
                name = e.KEY.get(item.code)
                if not isinstance(name, str):
                    continue
                key = name.removeprefix("KEY_")
                if key in MODIFIERS:
                    (keys.add if item.value else keys.discard)(key)
                elif item.value and (combo := shortcut(keys, key)):
                    emit("shortcut", keys=combo)
        except OSError:
            loop.remove_reader(dev.fd)
            keys.clear()

    with ExitStack() as stack:
        for path in list_devices():
            try:
                device = stack.enter_context(closing(InputDevice(path)))
                codes = device.capabilities().get(e.EV_KEY, [])
            except OSError:
                continue
            if not (e.KEY_A in codes or e.BTN_LEFT in codes):
                device.close()
                continue
            loop.add_reader(device.fd, receive, device)
            stack.callback(loop.remove_reader, device.fd)
        yield
