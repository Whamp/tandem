"""Offline candidate filters for the Elephant study. No planner or executor hooks."""

import re
from collections import defaultdict
from dataclasses import replace

from freefall.live.resolve import words
from tandem.eval.cases import Case


def compatible(target: str, label: str) -> bool:
    """Reject conflicting directions, numbers and changes to the scope of an action."""
    requested, candidate = set(words(target)), set(words(label))
    for opposites in ({"left", "right"}, {"up", "down"}, {"clockwise", "counterclockwise"}):
        source, dest = requested & opposites, candidate & opposites
        if source and dest and source.isdisjoint(dest):
            return False
    numbers = {word for word in requested if word.isdecimal()}
    if numbers and any(word.isdecimal() and word not in numbers for word in candidate):
        return False
    broad = {"all", "every", "everything", "everywhere", "entire"}
    if candidate & broad and not requested & broad:
        return False
    if "silently" in requested and "silently" not in candidate:
        return False
    if "silently" in candidate and not (requested & {"silently", "without", "stay", "keep"}):
        return False
    return True


def filtered(case: Case) -> Case:
    """Check the full list before ranking. Require a unique explicit row for duplicate buttons."""
    groups: dict[str, list[str]] = defaultdict(list)
    for title in case.options:
        groups[title.partition(" [")[0].casefold()].append(title)

    keep = set()
    for label, titles in groups.items():
        if not compatible(case.target, label):
            continue
        if len(titles) == 1:
            keep.add(titles[0])
            continue
        matches = []
        for title in titles:
            row = title.partition(" [")[2].removesuffix("]")
            if row and re.search(rf"(?:\(|\b(?:for|in|on|named)\s+){re.escape(row)}(?:\)|$)", case.target, re.I):
                matches.append(title)
        if len(matches) == 1:
            keep.add(matches[0])
    return replace(case, options=tuple(title for title in case.options if title in keep))
