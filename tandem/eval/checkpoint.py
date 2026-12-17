"""Replay an exact, newly visible label in the same window after a Freefall press."""

import json
from typing import Any


def confirmed(expect: str, before: list[str], after: list[str], check: dict[str, Any]) -> bool:
    """Require agreement from the fresh Freefall table and Cua's stable observation."""
    if not expect or expect in before or expect not in after:
        return False
    if check.get("status") != "satisfied" or not check.get("stable"):
        return False
    # A substring selector can also find a command ("Zoom to 100%") instead of a value.
    observed = json.loads(check["predicates"][0]["observed_json"] or "{}")
    return observed.get("label", "").strip() == expect
