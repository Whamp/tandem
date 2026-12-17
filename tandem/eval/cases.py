"""Synthetic Omarchy selection tasks. No bindings or events are executed."""

from dataclasses import dataclass
from pathlib import Path
from random import Random

from freefall.live.resolve import score_candidate, words


@dataclass(frozen=True)
class Case:
    """One labeled selection, with its task and split kept out of the request."""

    group: str
    task: str
    variant: str
    calibration: bool
    target: str
    options: tuple[str, ...]
    gold: str | None
    focus: str | None = None

    @property
    def key(self) -> str:
        return f"{self.group}/{self.task}/{self.variant}"

    @property
    def shortlist(self) -> tuple[str, ...]:
        """Rank large lists by Freefall word overlap, retaining the original display order."""
        if self.group == "chrome" and self.focus != "Chrome":
            return ()
        if len(self.options) <= 19:
            return self.options
        tokens = words(self.target)
        ranked = sorted(
            self.options,
            key=lambda title: score_candidate(tokens, None, {"title": title, "role": "AXMenuItem"}),
            reverse=True,
        )
        keep = set(ranked[:19])
        return tuple(title for title in self.options if title in keep)

    @property
    def needs_call(self) -> bool:
        """Collect all nonliteral choices, including row matches used by the stronger baseline."""
        return bool(self.shortlist) and not any(words(label) == words(self.target) for label in self.shortlist)


def load_cases(*, validation: bool = False) -> list[Case]:
    """Keep all variants of a target together and all fresh controls out of calibration."""
    groups: dict[str, list[list[str]]] = {}
    source = "validation.txt" if validation else "targets.txt"
    group = "control"
    for line in Path(__file__).with_name(source).read_text().splitlines():
        if line.startswith("["):
            group = line.strip("[]")
        elif line and not line.startswith("#"):
            groups.setdefault(group, []).append(line.split("|"))

    cases = []
    for group, tasks in groups.items():
        for index, (label, first, second, *context) in enumerate(tasks):
            rng = Random(label if validation else f"{group}/{label}")
            pool = [label, *context[1].split(",")] if context else [task[0] for task in tasks]
            rng.shuffle(pool)
            options = tuple(pool)
            missing = tuple(item for item in pool if item != label)
            variants = [
                ("literal", label, options, label),
                ("paraphrase", first, options, label),
                ("alternate", second, options, label),
                ("missing", first if validation else label, missing, None),
            ]
            if context:
                containers, nearby = context
                left, right = containers.split(",")
                pair = nearby.split(",") if validation else list(missing)
                pair.extend([f"{label} [{left}]", f"{label} [{right}]"])
                rng.shuffle(pair)
                named = f"{label} [{right if validation else left}]"
                target = f"{first} ({right})" if validation else f"{label} for {left}"
                variants.append(("ambiguous", second if validation else label, tuple(pair), None))
                variants.append(("row", target, tuple(pair), named))
                if not validation:
                    variants.append(("reversed", target, tuple(reversed(pair)), named))
            elif group == "chrome":
                variants.append(("focus", first, options, None))
            else:
                variants.append(("reversed", first, tuple(reversed(options)), label))
            for variant, target, choices, gold in variants:
                focus = None
                if group == "chrome":
                    focus = "Editor" if variant == "focus" else "Chrome"
                calibration = not validation and index % 3 == 0
                cases.append(Case(group, label, variant, calibration, target, choices, gold, focus))
    return cases
