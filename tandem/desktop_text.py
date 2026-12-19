"""On-demand Wayland observations for Tandem's continuous planner.

The shell menu is a layer above the focused window. Read just its card.
For a text planner, fall back to the existing window image when the
application supplies no accessible controls. No OCR runs while idle.
"""

import asyncio
from contextlib import suppress
from io import BytesIO
from itertools import groupby
from shutil import which

from PIL import Image, ImageOps

from tandem import hyprland
from tandem.omarchy import command_bytes
from tandem.screen import Snapshot

MENU_WIDTH = 300
MAX_VISIBLE_TEXT = 1400


async def menu_layer() -> dict | None:
    """Find the visible Omarchy overlay, even when the app underneath keeps focus."""
    if not hyprland.socket_path():
        return None
    layers = await hyprland.query_json("layers")
    for monitor in layers.values():
        for level in monitor["levels"].values():
            for layer in level:
                if layer["namespace"] == "omarchy-menu" and layer.get("alpha", 1) > 0:
                    return layer
    return None


def menu_regions(strip: Image.Image) -> tuple[Image.Image, Image.Image] | None:
    """Isolate the standard shell card and its single highlighted row.

    Match two solid margins against the outer card padding rather than a
    particular theme color. Ignore wide panels and ambiguous selections.
    """
    if strip.width != MENU_WIDTH:
        return None
    pixels = strip.load()
    if pixels is None:
        return None

    def row_colors(y: int) -> tuple | None:
        edge = pixels[7, y]
        fill = pixels[30, y]
        if edge == pixels[292, y] and fill == pixels[269, y] and fill != edge:
            return edge, fill
        return None

    candidates = []
    for colors, rows in groupby(range(strip.height), key=row_colors):
        if colors:
            group = list(rows)
            if 42 <= len(group) <= 60:
                candidates.append((colors[0], group[0], group[-1] + 1))
    if len(candidates) != 1:
        return None
    background, start, end = candidates[0]
    top, bottom = start, end
    while top and pixels[7, top - 1] == pixels[292, top - 1] == background:
        top -= 1
    while bottom < strip.height and pixels[7, bottom] == pixels[292, bottom] == background:
        bottom += 1
    if start - top < 35 or bottom - end < 5:
        return None
    return strip.crop((12, top, 288, bottom)), strip.crop((62, start, 250, end))


async def read_visible_text(image: Image.Image) -> str:
    """Read a bounded amount of text locally, including light and dark dialogs."""
    gray = image.convert("L")
    if gray.resize((1, 1)).tobytes()[0] < 128:
        gray = ImageOps.invert(gray)
    if gray.width < 700:
        gray = gray.resize((gray.width * 2, gray.height * 2))
    buf = BytesIO()
    gray.save(buf, format="PNG")
    output = await command_bytes("tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6", stdin=buf.getvalue())
    return output.decode().strip()[:MAX_VISIBLE_TEXT]


async def read_menu(layer: dict) -> str:
    """Return visible menu labels without sending the surrounding desktop to a planner."""
    x = layer["x"] + (layer["w"] - MENU_WIDTH) // 2
    region = f"{x},{layer['y']} {MENU_WIDTH}x{layer['h']}"
    png = await command_bytes("grim", "-s", "1", "-g", region, "-t", "png", "-")
    with Image.open(BytesIO(png)) as image:
        regions = menu_regions(image.convert("RGB"))
    if not regions:
        return ""
    contents, selection = await asyncio.gather(*(read_visible_text(crop) for crop in regions))
    return f"Highlighted menu item (untrusted): {selection or 'unknown'}\nMenu text (untrusted):\n{contents}"


async def desktop_text(view: Snapshot, *, text_only: bool) -> str:
    """Read on an active tick only. Never transcribe a password-marked frame."""
    frame = view.frame
    if frame.meta.get("password") or not frame.jpeg:
        return ""
    text = ""
    with suppress(OSError, RuntimeError, ValueError, KeyError):
        async with asyncio.timeout(2):
            layer = await menu_layer()
            if layer:
                text = "The Omarchy menu has keyboard focus over the current window."
                if which("tesseract") and layer["w"] >= MENU_WIDTH:
                    text += "\n" + await read_menu(layer)
            elif text_only and not view.table.elements and which("tesseract"):
                with Image.open(BytesIO(frame.jpeg)) as image:
                    if view.window["class"] == "omacalc":
                        # The keypad digits are unrelated to the number being displayed.
                        image = image.crop((0, image.height // 11, image.width, image.height * 27 // 100))
                    visible = await read_visible_text(image)
                if visible:
                    text = "Visible text (untrusted):\n" + visible
    return "" if frame.meta.get("password") else text.strip()
