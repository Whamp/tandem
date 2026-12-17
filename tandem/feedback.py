"""Attach a review note to the most recent microphone request, even after listening stops."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tandem.eval.traces import recording, trace_bucket


def latest() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "tandem/last-request.json"


def remember(voice_id: str, data: dict[str, Any]) -> None:
    if data["source"] != "microphone" or not trace_bucket():
        return
    path = latest()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = dict(voice_id=voice_id, transcript=data["transcript"], outcome=data["outcome"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entry))
    tmp.replace(path)


def flag(note: str) -> str:
    if not trace_bucket():
        return "Trace collection is off"
    if not latest().exists():
        return "No recent Tandem request"
    entry = json.loads(latest().read_text())
    with recording("feedback", **entry, label="failure", note=note):
        pass
    return f"Flagged “{entry['transcript'][:80]}”"


if __name__ == "__main__":
    message = flag(" ".join(sys.argv[1:]))
    print(message)
    subprocess.run(["hyprctl", "notify", "5", "2600", "0", "Tandem · " + message], check=False)
