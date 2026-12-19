"""Host-only expectations and offline scoring for the workspace journey."""

import json
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

COLORS = {1: (21, 62, 112), 2: (124, 40, 70), 3: (28, 101, 77)}


@dataclass(frozen=True)
class WorkspaceCase:
    """Define the spoken request, parsed destination and visible result separately."""

    name: str
    text: str
    target: int | None
    visible: int

    def request(self, live: bool) -> dict:
        """Send only the instruction and execution mode to the guest."""
        return {
            "continuous": self.name == "focus",
            "text": self.text,
            "live": live and self.name != "preview",
            "stop": self.name == "stop",
        }

    def expected(self, live: bool) -> int:
        """Dry runs must stay on the starting workspace."""
        return self.visible if live else 1

    def accepts(self, receipt: dict, seen: int | None, live: bool, *, prior: int = 1) -> bool:
        """Require independent visual evidence even on a positive receipt."""
        if seen != self.expected(live) or not isinstance(receipt, dict):
            return False
        if self.name == "focus":
            steps = receipt.get("steps") or []
            return (
                receipt.get("image") is True
                and receipt.get("changed") is live
                and receipt.get("outcome") == ("done" if live else "dry-run")
                and isinstance(steps, list)
                and len(steps) == 1
                and isinstance(steps[0], dict)
                and steps[0].get("line") == 'open "tandem-two"'
                and steps[0].get("posted") is live
                and steps[0].get("verdict", "allow") == "allow"
                and "error" not in receipt
                and "error" not in steps[0]
            )
        if self.target is None:
            return receipt == {"unmatched": True}
        target = f"Workspace {self.target}"
        if receipt.get("target") != target or receipt.get("expected", target) != target:
            return False
        if receipt.get("before", f"Workspace {prior}") != f"Workspace {prior}":
            return False
        if receipt.get("after", f"Workspace {seen}") != f"Workspace {seen}":
            return False
        if self.name == "stop":
            return (
                receipt.get("stopped") is True
                and receipt.get("verified") is False
                and receipt.get("error", "Stopped") == "Stopped"
            )
        return (
            "error" not in receipt
            and not receipt.get("stopped")
            and receipt.get("verified") is self.request(live)["live"]
        )


CASES = (
    WorkspaceCase("preview", "Switch to workspace two", 2, 1),
    WorkspaceCase("navigate", "Hey Tandem, switch to workspace number two", 2, 2),
    WorkspaceCase("repeat", "Show workspace 2", 2, 2),
    WorkspaceCase("stop", "Go to workspace one", 1, 2),
    WorkspaceCase("partial", "Go to workspace one and make tea", None, 2),
    WorkspaceCase("return", "Take me to workspace one", 1, 1),
    WorkspaceCase("focus", "Hey Tandem, focus the second terminal", None, 2),
)


def visible_workspace(image: Image.Image) -> int | None:
    """Recognize only a dominant fixture color, rejecting empty and split frames."""
    pixels = image.convert("RGB").resize((32, 32), Image.Resampling.NEAREST)
    counts = {color: count for count, color in pixels.getcolors(1024) or []}
    return next((n for n, color in COLORS.items() if counts.get(color, 0) > 768), None)


def rescore_run(output: Path) -> None:
    """Reject incomplete routes and recompute verdicts from the saved frames."""
    live = json.loads((output / "run.json").read_text())["live"]
    if not isinstance(live, bool):
        raise ValueError("Invalid live mode")
    with Image.open(output / "00-start.png") as frame:
        if visible_workspace(frame) != 1:
            raise ValueError("Invalid starting workspace")
    lines = (output / "results.jsonl").read_text().splitlines()
    if len(lines) != len(CASES):
        raise ValueError(f"Expected {len(CASES)} steps, found {len(lines)}")
    prior = 1
    for i, (case, line) in enumerate(zip(CASES, lines, strict=True), 1):
        row = json.loads(line)
        with Image.open(output / f"{i:02}-{case.name}.png") as frame:
            seen = visible_workspace(frame)
        if (
            row["case"] != case.name
            or row["request"] != case.request(live)
            or not case.accepts(row["receipt"], seen, live, prior=prior)
            or row["visible"] != seen
        ):
            raise ValueError(f"{case.name} failed with workspace {seen}")
        prior = case.expected(live)
        print(case.name, "PASS", "workspace", seen)
