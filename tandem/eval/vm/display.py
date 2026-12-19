"""Read visible text and recognize fixture screens on the host, live or offline."""

import re
import subprocess
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps

from tandem.eval.vm.workspaces import visible_workspace

TERMINALS = {1: "one", 2: "two", 3: "three"}
MENU_LABELS = {
    "system": {"about", "screensaver", "lock", "suspend", "logout", "reboot", "shutdown"},
    "main": {"apps", "appearance", "trigger", "setup", "install", "remove", "update", "learn"},
    "appearance": {"theme", "background", "icons", "dock"},
}


@dataclass(frozen=True)
class Display:
    """Keep planner-visible text separate from the host's classification."""

    screen: str
    text: str
    readout: str = ""

    def matches(self, state: dict) -> bool:
        """Cross-check the pixels against Hyprland's independently reported foreground."""
        menu = self.screen in MENU_LABELS
        if self.screen == "unknown" or state.get("menu") is not menu:
            return False
        if self.screen == "calculator":
            return state.get("active") == "omacalc"
        return state.get("active") == ("tandem-one" if menu else f"tandem-{self.screen}")


def read_text(frame: Image.Image) -> str:
    """Read English UI labels from the dark guest display using local Tesseract."""
    data = BytesIO()
    ImageOps.invert(frame.convert("L")).save(data, "PNG")
    return (
        subprocess.check_output(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6"], input=data.getvalue(), timeout=10
        )
        .decode()
        .strip()
    )


def highlighted_menu_row(frame: Image.Image) -> str:
    """Read the selection that gets lost in plain full-screen OCR.

    In the stock shell the centered menu is 300 pixels wide. Its selected
    row has 50 pixels of uninterrupted gray on both sides of the label.
    Omit the hint when this geometry is absent or ambiguous.
    """
    if frame.width < 300:
        return ""
    x = frame.width // 2
    selected = (31, 34, 35)
    rows = [y for y in range(frame.height) if frame.getpixel((x - 120, y)) == frame.getpixel((x + 120, y)) == selected]
    if len(rows) != 50 or rows[-1] - rows[0] != 49:
        return ""
    # Exclude the icon on the left and the submenu arrow on the right.
    return read_text(frame.crop((x - 88, rows[0], x + 100, rows[-1] + 1)))


def observe_display(frame: Image.Image) -> Display:
    """Recognize a whole terminal, a menu with distinct labels, or a numeric keypad."""
    width, height = frame.size
    # Exclude the clock and status icons, which change between fresh boots.
    text = read_text(frame.crop((0, height // 20, width, height)))
    words = set(re.findall("[a-z]+", text.lower()))
    menus = [name for name, labels in MENU_LABELS.items() if len(labels & words) >= 3]
    if len(menus) == 1:
        return Display(menus[0], text)
    if "789456123" in re.sub(r"\D", "", text):
        # Calculator tiles on the right. Read the value separately from the keypad.
        value = read_text(frame.crop((width * 53 // 100, height // 12, width * 97 // 100, height * 31 // 100)))
        return Display("calculator", text, value)
    workspace = visible_workspace(frame)
    return Display(TERMINALS[workspace] if workspace and not menus else "unknown", text)
