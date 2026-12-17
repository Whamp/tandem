"""Turn complete navigation requests into known Omarchy targets, never shell commands."""

import json
import re
from pathlib import Path

from tandem.eval.planner import Terra, plan
from tandem.eval.traces import bucket_file

WEB_APPS = ("Google Calendar", "Google Messages", "Gmail", "Proton Mail", "Microsoft Outlook")
TARGETS = (*WEB_APPS, "Browser", "T3 Code", *(f"Workspace {n}" for n in range(1, 11)))
DEFAULTS = {
    "calendar": "Google Calendar",
    "schedule": "Google Calendar",
    "t3": "T3 Code",
    "g mail": "Gmail",
    "google mail": "Gmail",
    "google email": "Gmail",
    "messages": "Google Messages",
    "t three code": "T3 Code",
    "outlook": "Microsoft Outlook",
    "chrome": "Browser",
    "chromium": "Browser",
}
STOP = {"stop", "stop listening", "turn off tandem", "go to sleep"}
REQUEST = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?(?:open|show(?: me)?|switch to|go to|bring up|focus|launch|take me to|pull up) (.+?)(?: please)?$"
)


def app_names(path: Path | None = None) -> dict[str, str]:
    names = {target.lower(): target for target in TARGETS}
    for n, word in enumerate("one two three four five six seven eight nine ten".split(), 1):
        names[f"workspace {word}"] = f"Workspace {n}"
    names.update(DEFAULTS)
    path = path or bucket_file().with_name("apps.json")
    if path.exists():
        for name, target in json.loads(path.read_text()).items():
            if target not in TARGETS or not name.strip():
                raise ValueError(f"Unknown Tandem app mapping: {name} -> {target}")
            names[name.strip().lower()] = target
    return names


def normalize_voice(text: str) -> str:
    text = re.sub(r"[^a-z0-9']+", " ", text.lower()).strip()
    text = text.replace("workspace number ", "workspace ")
    return re.sub(r"^(?:(?:hey|okay|ok) )?tandem ", "", text)


def navigation_plan(text: str, names: dict[str, str]) -> list[str]:
    """Match the entire utterance. Never run a prefix of a partly understood request."""
    actions = []
    for part in re.split(" (?:and then|then|and) ", text):
        request = REQUEST.fullmatch(part)
        if not request:
            return []
        name = request[1]
        target = names.get(name) or names.get(re.sub(r"^(my|the) ", "", name))
        if not target:
            return []
        actions.append(target)
    return actions


async def interpret_request(text: str, names: dict[str, str], model: str, terra: Terra | None) -> list[str]:
    prompt = (
        "Interpret a spoken instruction to launch or focus apps or switch workspaces. "
        "Return only a JSON array of the exact target values in order. Use [] for conversation, negation, "
        "ambiguity, missing mappings or ANY other action, including requests to read or change content. "
        "Do not guess the user's preferred email app.\n"
        f"Names and targets: {json.dumps(names)}\nSpeech: {json.dumps(text)}"
    )
    answer = await plan(prompt, effort="low", model=model, terra=terra)
    actions = json.loads(answer)
    if not isinstance(actions, list) or any(x not in TARGETS for x in actions):
        raise ValueError("Invalid navigation plan")
    return actions
