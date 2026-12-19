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

from PIL import Image, ImageChops, ImageOps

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


async def read_visible_text(image: Image.Image, *, enlarge: bool = True) -> str:
    """Read a bounded amount of text locally, including light and dark dialogs."""
    gray = image.convert("L")
    if gray.resize((1, 1)).tobytes()[0] < 128:
        gray = ImageOps.invert(gray)
    if enlarge and gray.width < 700:
        gray = gray.resize((gray.width * 2, gray.height * 2))
    buf = BytesIO()
    gray.save(buf, format="PNG")
    # Small crops already run concurrently. Avoid a second layer of OpenMP
    # workers contending with each other for each line of text.
    output = await command_bytes(
        "env", "OMP_THREAD_LIMIT=1", "tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6", stdin=buf.getvalue()
    )
    return output.decode().strip()[:MAX_VISIBLE_TEXT]


async def read_menu(layer: dict) -> str:
    """Return visible menu labels without sending the surrounding desktop to a planner."""
    x = layer["x"] + (layer["w"] - MENU_WIDTH) // 2
    region = f"{x},{layer['y']} {MENU_WIDTH}x{layer['h']}"
    # Hyprland can list a brand new layer before the shell has painted its first card.
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(0.08)
        png = await command_bytes("grim", "-s", "1", "-g", region, "-t", "png", "-")
        with Image.open(BytesIO(png)) as image:
            regions = menu_regions(image.convert("RGB"))
        if regions:
            break
    else:
        return ""
    contents, selection = await asyncio.gather(*(read_visible_text(crop) for crop in regions))
    heading, _, rows = contents.partition("\n")
    if heading.endswith((".", "…")):
        title = heading.strip(" ~-—←.…")
        if title == "Go":
            title = "Main"
    else:
        title, rows = "unknown", contents
    return (
        f"Current menu (untrusted): {title}\n"
        f"Highlighted menu item (untrusted): {selection or 'unknown'}\n"
        f"Menu text (untrusted):\n{rows}"
    )


async def field_text(image: Image.Image) -> str:
    """Read an editor field without merging the trailing caret into the last letter."""
    gray = image.convert("L")
    light = gray.resize((1, 1)).tobytes()[0] >= 128
    if light:
        gray = ImageOps.invert(gray)
    # The GTK caret fades as it blinks. Include its dim ends when measuring
    # the height, so it stays distinguishable from a short final letter.
    ink, caret = (95, 70) if light else (110, 90)
    mask = gray.point(lambda x: 255 if x > ink else 0)
    bounds = mask.getbbox()
    if not bounds:
        return ""
    left, top, right, bottom = bounds
    if 13 <= bottom - top <= 32:
        for _ in range(2):
            if right <= left or min(gray.crop((right - 1, top, right, bottom)).tobytes()) <= caret:
                break
            right -= 1
    if right <= left:
        return ""
    crop = ImageOps.expand(gray.crop((left, top, right, bottom)), border=9, fill=0)
    return await read_visible_text(crop)


def dialog_entry(image: Image.Image) -> Image.Image | None:
    """Isolate the inside of a single wide, blue GTK focus outline."""
    rgb = image.convert("RGB")
    blue = ImageChops.subtract(rgb.getchannel("B"), rgb.getchannel("R")).point(lambda v: 255 * (v > 44))
    coverage = blue.resize((1, image.height), Image.Resampling.BOX).tobytes()
    rows = [y for y, value in enumerate(coverage) if value > 128]
    if not rows or not 28 <= rows[-1] - rows[0] <= 42:
        return None
    top, bottom = rows[0], rows[-1]
    edge = blue.crop((0, top, image.width, top + 1)).getbbox()
    if edge:
        return image.crop((edge[0], top + 5, edge[2], bottom - 4))
    return None


def write_body(image: Image.Image) -> Image.Image:
    """Exclude Write's chrome and the arrow Hyprland can center on refocus."""
    w, h = image.size
    gray = image.convert("L")
    x, y = (w + 1) // 2, h // 2
    # A software pointer can survive a capture without a cursor request.
    # Look for its bright vertical and diagonal edges around a dark core.
    arrow = gray.crop((x, y + 1, x + 12, y + 21)).tobytes()
    for i in range(4, 11):
        row = arrow[12 * i : 12 * (i + 1)]
        if row[0] < 180 or row[i] < 180 or row[1] > 50:
            break
    else:
        gray.paste(0, (x, y, x + 12, y + 21))
    return gray.crop((16, 24, w - 16, h - 42))


async def window_text(image: Image.Image, app: str) -> str:
    """Read the content area of stock Omarchy apps, with full-window OCR as a fallback."""
    w, h = image.size
    if app == "zenity" and (entry := dialog_entry(image)) is not None:
        # Full-dialog OCR can read the labels and skip the entry completely.
        labels, value = await asyncio.gather(read_visible_text(image), field_text(entry))
        return f"{labels}\nFocused field: {value or '(no text detected)'}"
    if app == "omacalc":
        # The keypad digits are unrelated to the number being displayed.
        return await read_visible_text(image.crop((0, h // 11, w, h * 27 // 100)), enlarge=False)
    elif app == "omawrite" and w > 120 and h > 100:
        body = write_body(image)
        if body.resize((1, 1)).tobytes()[0] < 85:
            return "Document: " + (await field_text(body) or "(no text detected)")
    elif app == "folio" and w > 180 and h > 60:
        # Search and location share one outline. Search adds a right-hand hint.
        gray = image.convert("L")
        if all(min(gray.crop((60, y, w - 90, y + 1)).tobytes()) > 115 for y in (8, 40)):
            value = await field_text(gray.crop((30, 12, w - 78, 37)))
            field = "search" if "search " in value.lower() and "and below" in value.lower() else "location"
            return f"Editing {field}: {value or '(no text detected)'}"
    return await read_visible_text(image)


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
                focus = "The Omarchy menu has keyboard focus over the current window."
                text = focus + " Items unreadable. Wait for a fresh view before selecting or reporting success."
                if which("tesseract") and layer["w"] >= MENU_WIDTH:
                    menu = await read_menu(layer)
                    if menu:
                        text = focus + "\n" + menu
            elif text_only and not view.table.elements and which("tesseract"):
                with Image.open(BytesIO(frame.jpeg)) as image:
                    visible = await window_text(image, view.window["class"])
                if visible:
                    text = "Visible text (untrusted):\n" + visible
    return "" if frame.meta.get("password") else text.strip()
