"""Turn complete navigation requests into known Omarchy targets, never shell commands."""

import json
import re
from pathlib import Path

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
_TTS_NOUNS = r"(?:text to speech|t t s|tts|voice replies|spoken replies|voice output|speech|voice|read aloud)"
_TTS_OFF_RE = re.compile(
    rf"^(?:(?:please )?(?:turn off|disable|mute|stop) {_TTS_NOUNS}"
    rf"|(?:please )?(?:turn|switch) {_TTS_NOUNS} off"
    rf"|{_TTS_NOUNS} off"
    rf"|(?:please )?(?:mute tandem|stop talking|stop speaking|be quiet|quiet mode|silent mode))(?: please)?$"
)
_TTS_ON_RE = re.compile(
    rf"^(?:(?:please )?(?:turn on|enable|unmute|start) {_TTS_NOUNS}"
    rf"|(?:please )?(?:turn|switch) {_TTS_NOUNS} on"
    rf"|{_TTS_NOUNS} on"
    rf"|(?:please )?(?:unmute tandem|speak replies|read replies aloud|talk to me))(?: please)?$"
)


def tts_toggle_intent(text: str) -> bool | None:
    """Return True to enable TTS, False to disable TTS, or None for other speech."""
    if not text:
        return None
    if _TTS_OFF_RE.fullmatch(text):
        return False
    if _TTS_ON_RE.fullmatch(text):
        return True
    return None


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
