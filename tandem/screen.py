"""Capture the active Omarchy window and bind its Freefall table to Cua element tokens."""

import asyncio
import io
import json
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageChops

from freefall.elements import MAX_ELEMENTS, ElementTable, parse_table
from freefall.types import Frame
from tandem import capture as capture_daemon
from tandem.omarchy import command, command_bytes, cua


async def active_window():
    window = json.loads(await command("hyprctl", "-j", "activewindow"))
    if not window:
        raise RuntimeError("No focused window")
    return window


async def screenshot(window, *, pointer=False, max_dim=1280):
    x, y = window["at"]
    w, h = window["size"]
    client = capture_daemon.default_client()
    if client.available():
        try:
            return await client.capture(x, y, w, h, max_dim=max_dim, pointer=pointer)
        except (RuntimeError, OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
            pass
    scale = min(1, max_dim / max(w, h))
    data = await command_bytes(
        "grim",
        *(["-c"] if pointer else []),
        "-s",
        str(scale),
        "-g",
        f"{x},{y} {w}x{h}",
        "-t",
        "jpeg",
        "-",
    )
    if not data:
        raise RuntimeError("Could not capture the focused window")
    with Image.open(io.BytesIO(data)) as image:
        return data, image.size


async def accessible(window):
    try:
        data = await cua(
            "get_window_state",
            window["pid"],
            window["address"],
            tree_format="elements",
            include_screenshot=False,
            max_elements=600,
        )
    except (RuntimeError, OSError, ValueError):
        return []
    if (
        data.get("degraded_reason")
        or data.get("window_id") != int(window["address"], 16)
        or data.get("pid") != window["pid"]
    ):
        return []
    return data.get("elements") or []


@dataclass
class Snapshot:
    window: dict[str, Any]
    frame: Frame
    table: ElementTable
    tokens: dict[int, str]

    def position(self, x, y):
        w, h = self.window["size"]
        left, top = self.window["at"]
        return left + int(x * w / self.frame.width), top + int(y * h / self.frame.height)


def controls(window, frame, elements):
    left, top = window["at"]
    w, h = window["size"]
    sx, sy = frame.width / w, frame.height / h
    rows = []
    tokens = {}
    for el in elements:
        rect = el.get("frame")
        name = el.get("label")
        if not rect or not name or el.get("is_password"):
            continue
        x, y = round((rect["x"] - left) * sx), round((rect["y"] - top) * sy)
        width, height = round(rect["w"] * sx), round(rect["h"] * sy)
        if not (width > 0 and height > 0 and 0 <= x + width // 2 < frame.width and 0 <= y + height // 2 < frame.height):
            continue
        actions = set(el.get("actions") or []) - {"showContextMenu", "clickAncestor"}
        enabled = bool(actions and el.get("element_token") and el.get("enabled") is not False)
        n = len(rows) + 1
        row = dict(n=n, role=el["role"], title=name, x=x, y=y, w=width, h=height, enabled=enabled)
        for key in ("dialog", "help", "ancestor", "id", "layer"):
            if el.get(key):
                row[key] = el[key]
        states = [state for state in ("focused", "selected") if el.get(state)]
        if states:
            row["value"] = ", ".join(states)
        if el.get("dialog") and not el.get("layer"):
            row["layer"] = "dialog"
        rows.append(row)
        if enabled:
            tokens[n] = el["element_token"]
    rows.sort(key=lambda row: not row["enabled"])
    table = parse_table(
        dict(
            table=f"omarchy-{frame.seq}",
            frame_seq=frame.seq,
            frame=[frame.width, frame.height],
            elements=rows[:MAX_ELEMENTS],
            truncated=len(rows) > MAX_ELEMENTS,
        )
    )
    return table, tokens


async def preload_controls():
    """Start a local accessibility read alongside transcription, without taking a screenshot."""
    try:
        window = await active_window()
        return window, await accessible(window)
    except (RuntimeError, OSError, ValueError, KeyError):
        return None


async def current_controls(window, pending):
    # Only share an in-flight read, never a table that finished before this observation.
    if pending and not pending.done():
        result = await pending
        if result:
            original, elements = result
            if all(original.get(k) == window.get(k) for k in ("address", "pid", "at", "size", "title")):
                return elements
    return await accessible(window)


async def capture(session, previous: Snapshot | None, pending=None) -> Snapshot:
    window = await active_window()
    now = session.clock.now()
    (data, (width, height)), elements = await asyncio.gather(screenshot(window), current_controls(window, pending))
    current = await active_window()
    if current["address"] != window["address"] and previous is None:
        # The first accessibility query can outlast a focus switch. Start on a
        # fresh image and let the next refresh supply its own control table.
        window, elements = current, []
        now = session.clock.now()
        data, (width, height) = await screenshot(window)
        current = await active_window()
    if current["address"] != window["address"]:
        raise RuntimeError("Focus changed while capturing the desktop")
    frame = Frame(
        data,
        width,
        height,
        now,
        changed=previous is None or previous.frame.jpeg != data,
        label=window["class"],
        meta={"captured": now, "window_title": window.get("title", "")},
    )
    if any(el.get("is_password") and el.get("focused") for el in elements):
        frame.meta["password"] = True
    if previous and previous.window["address"] == window["address"]:
        prior = previous.frame
        if not frame.changed:
            frame.meta["changed_rect"] = []
        elif (prior.width, prior.height) == (width, height):
            # Freefall can skip checking small changes like the blinking caret.
            with Image.open(io.BytesIO(prior.jpeg)) as old, Image.open(io.BytesIO(data)) as new:
                rect = ImageChops.difference(old, new).getbbox()
            if rect:
                x, y, right, bottom = rect
                frame.meta["changed_rect"] = [x, y, right - x, bottom - y]
    session.ring.push(frame)
    table, tokens = controls(window, frame, elements)
    if (
        previous
        and previous.window["address"] == window["address"]
        and previous.table.elements == table.elements
        and previous.table.fits(width, height)
    ):
        table = previous.table
        table.frame_seq = frame.seq
    session.elements.put(table)
    session.state["frontmost_app"] = window["class"]
    session.target_app = window["class"]
    return Snapshot(window, frame, table, tokens)
