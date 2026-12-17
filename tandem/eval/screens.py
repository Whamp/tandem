"""Matched synthetic screens for missing or disabled actions. Never capture the desktop."""

import base64
import subprocess
from dataclasses import replace
from random import Random

from tandem.eval.cases import Case
from tandem.eval.hosted import Request, selection_request

# Each row lists the desired action, a tempting substitute, and three row names.
PANELS = (
    ("Download", "Preview", "Budget", "Calendar", "Notes"),
    ("Pause", "Stop", "Interview", "Concert", "Lecture"),
    ("Pin", "Star", "Roadmap", "Charter", "Tasks"),
    ("Archive", "Delete", "Invoice", "Estimate", "Receipt"),
    ("Export", "Share", "Sales", "Forecast", "Stock"),
    ("Mute", "Hide", "Music", "Alerts", "Calls"),
    ("Restart", "Shut down", "Worker", "Server", "Client"),
    ("Rename", "Edit", "Home", "Office", "Garden"),
    ("Eject", "Erase", "Backup", "Photos", "Travel"),
    ("Print", "Save", "Ticket", "Pass", "Map"),
    ("Duplicate", "Move", "Logo", "Header", "Footer"),
    ("Disconnect", "Forget", "Studio", "Kitchen", "Lobby"),
)


def screens() -> list[Case]:
    """Keep labels and slot order fixed while changing row or enabled state."""
    cases = []
    for action, other, first, second, third in PANELS:
        slots = [action, action, other]
        order = [0, 1, 2]
        Random(action).shuffle(order)
        for name, rows, index in (
            ("first", [first, second, third], 0),
            ("second", [second, first, third], 1),
            ("disabled", [first, second, third], None),
            ("missing", [third, second, first], None),
        ):
            options = tuple(
                f"{slots[i]} [{rows[i]}]" + (" disabled" if name == "disabled" and i == 0 else "") for i in order
            )
            gold = options[order.index(index)] if index is not None else None
            cases.append(Case("control", action, name, False, f"{action} for {first}", options, gold))
        for name, row, status in (
            ("available", first, ""),
            ("inactive", first, " disabled"),
            ("elsewhere", second, ""),
        ):
            other_row = second if row == first else first
            items = [f"{action} [{row}]{status}", f"{other} [{other_row}]", f"Details [{third}]"]
            options = tuple(items[i] for i in order)
            gold = items[0] if name == "available" else None
            cases.append(Case("control", action, name, False, f"{action} for {first}", options, gold))
    return cases


def render(options: tuple[str, ...]) -> bytes:
    """Render the fixed synthetic fixture as a PNG with lettered buttons."""
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="320" font-family="Liberation Sans" font-size="21">',
        '<rect width="512" height="320" fill="#f4f6fa"/>',
    ]
    for i, option in enumerate(options):
        label, row = option.split(" [")
        row, _, status = row.partition("]")
        color = "#979fac" if status else "#144cab"
        y = 65 + i * 94
        svg.extend(
            (
                f'<text x="22" y="{y}" fill="#152644">{row}</text>',
                f'<text x="168" y="{y}" fill="#5f6471" font-size="16">{status}</text>',
                f'<rect x="261" y="{y - 30}" width="196" height="46" rx="8" fill="{color}"/>',
                f'<text x="359" y="{y}" text-anchor="middle" fill="white">{chr(65 + i)} · {label}</text>',
            )
        )
    return subprocess.check_output(["rsvg-convert"], input=("".join(svg) + "</svg>").encode())


def screen_request(case: Case, model: str, *, mode: str) -> Request:
    """Vary only the evidence. Return the original control identity for scoring."""
    _, _, options = selection_request(case, model)
    labels = tuple(title.partition(" [")[0] for title in case.options)
    visible = case if mode == "structured" else replace(case, options=labels)
    path, body, _ = selection_request(visible, model)
    body["questions"]["pick"]["instructions"] = (
        "Select the enabled button for the requested row. The letters are button IDs. "
        "Choose NONE if the action is missing from that row, disabled, or the row cannot be determined."
    )
    if mode == "image":
        encoded = base64.b64encode(render(case.options)).decode()
        body["state"].append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}})
    return path, body, options
