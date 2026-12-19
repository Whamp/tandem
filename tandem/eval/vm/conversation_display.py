"""Read only the stock guest's QEMU pixels. Never used to construct a planner prompt."""

import re
from dataclasses import dataclass

from PIL import Image, ImageOps

from tandem.eval.vm.display import MENU_LABELS, TERMINALS, highlighted_menu_row, observe_display, read_text
from tandem.eval.vm.workspaces import visible_workspace


@dataclass(frozen=True)
class Screen:
    """A visible surface and its independently read value, if applicable."""

    name: str
    value: str = ""

    def matches(self, name: str, value: str) -> bool:
        """A blank document must be blank. An unspecified menu row can be any row."""
        if name == "interrupted":
            name = "tandem-one"
        return self.name == name and (self.value == value or (name == "root" and not value))


UNKNOWN = Screen("unknown")


def field_value(crop: Image.Image) -> str:
    """Read the entire foreground ink, omitting a single thin vertical insertion bar."""
    gray = crop.convert("L")
    mask = gray.point(lambda x: 255 * (x > 90))
    bounds = mask.getbbox()
    if not bounds:
        return ""
    left, top, right, bottom = bounds
    for _ in range(2):
        column = mask.crop((right - 1, top, right, bottom)).tobytes()
        if column.count(255) < bottom - top - 1:
            break
        right -= 1
        if right == left:
            return ""
    tight = ImageOps.expand(gray.crop((left, top, right, bottom)), border=8, fill=0)
    return read_text(tight.resize((tight.width * 3, tight.height * 3))) or "(unreadable)"


def clear_below_first_line(frame: Image.Image) -> bool:
    """Write tasks require one line at most. Reject extra ink even if OCR skips it."""
    w, h = frame.size
    below = frame.crop((20, 72, w - 20, h - 42)).convert("L")
    bounds = below.point(lambda x: 255 * (x > 90)).getbbox()
    if not bounds:
        return True
    # QEMU also draws the pointer. Only accept a single stock arrow with
    # its full diagonal outline and black interior in the lossless capture.
    mark = below.crop(bounds)
    if mark.size != (12, 20):
        return False
    pixels = mark.tobytes()
    for i in range(3, 11):
        row = pixels[mark.width * i : mark.width * (i + 1)]
        if row[0] != 255 or row[1] != 0 or row[i] <= 220:
            return False
    return True


def editing_files_bar(frame: Image.Image) -> bool:
    """Check for both sides of the stock Files edit outline."""
    return all(frame.getpixel(p) == (255, 214, 10) for p in ((35, 8), (200, 8), (410, 40)))


def foreground_crop(image: Image.Image, state: dict) -> Image.Image | None:
    """Require a visible active border where Hyprland says the window is."""
    if not state.get("at") or not state.get("size"):
        return None
    x, y = state["at"]
    w, h = state["size"]
    if not (0 < x < x + w <= image.width and 0 < y < y + h <= image.height and h > 80):
        return None
    if image.getpixel((x - 1, y + 40)) != (255, 255, 255):
        return None
    return image.crop((x, y, x + w, y + h))


def read_screen(image: Image.Image, state: dict) -> Screen:
    """Identify a menu, terminal or application from a full VGA capture and compositor receipt."""
    app = state["class"]
    if not app:
        return UNKNOWN
    if state["menu"]:
        menu = observe_display(image).screen
        if app != "tandem-one" or menu not in MENU_LABELS:
            return UNKNOWN
        return Screen("root" if menu == "main" else menu, highlighted_menu_row(image))

    frame = foreground_crop(image, state)
    if frame is None:
        return UNKNOWN
    w, h = frame.size
    if app.startswith("tandem-"):
        workspace = visible_workspace(frame)
        if workspace and app == f"tandem-{TERMINALS[workspace]}":
            return Screen(app)
    elif app == "omacalc":
        if "789456123" in re.sub(r"\D", "", read_text(frame)):
            return Screen(app, read_text(frame.crop((0, h // 11, w, h * 27 // 100))))
    elif app == "omawrite" and state["title"].endswith("Untitled.md - Write") and w > 40 and h > 114:
        if not clear_below_first_line(frame):
            return UNKNOWN
        value = field_value(frame.crop((20, 24, w - 20, 72)))
        if bool(value) == state["title"].startswith("*"):
            return Screen(app, value)
    elif app == "folio" and state["title"] == "Home" and w > 420:
        if editing_files_bar(frame):
            value = field_value(frame.crop((30, 12, w - 78, 37)))
            if re.search(r"\bSearch\b.*\bbelow\b", value, re.IGNORECASE):
                return Screen("folio-search", value)
            return Screen(app, value or "(editing)")
        if "recents" in read_text(frame).lower():
            return Screen(app)
    elif app == "zenity" and state["title"] in {"Tandem notes", "Preview ready"}:
        labels = read_text(frame)
        if state["title"] in labels:
            # Read the label separately. The nearby I-beam confuses page-level OCR.
            if (
                state["title"] == "Tandem notes"
                and field_value(ImageOps.invert(frame.crop((25, 84, 190, 116)))) == "Project name"
            ):
                # The centered pointer can be either an arrow or an I-beam.
                field = ImageOps.invert(frame.crop((42, 122, w - 42, 146)))
                center = field.width // 2
                tip = field.crop((center - 10, 0, center + 20, 3)).convert("L")
                if max(tip.tobytes()) > 90:
                    field.paste("black", (center - 10, 0, center + 20, field.height))
                return Screen(app, field_value(field))
            if "ready" in labels:
                return Screen("popup")
    return UNKNOWN
