"""Keep a click-through Omarchy indicator visible for the life of a voice session."""

import os
import subprocess
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def voice_status(work: str, *, enabled: bool, live: bool) -> Generator[Callable[[str], None], None, None]:
    if not enabled:
        yield print
        return

    path = Path(work) / "status"
    path.write_text("Starting…")
    idle = "Listening" if live else "Listening · dry run"
    env = dict(os.environ, TANDEM_STATUS=str(path), TANDEM_IDLE=idle)
    with subprocess.Popen(["qs", "-p", Path(__file__).with_name("VoiceStatus.qml")], env=env) as panel:
        last = ""

        def update(message: str) -> None:
            nonlocal last
            if panel.poll() is not None:
                raise RuntimeError("Tandem listening indicator closed")
            if message == last and message.endswith("…"):
                return
            last = message
            path.write_text(message)
            if message != "Hearing speech":
                print(message, flush=True)

        try:
            yield update
        finally:
            panel.terminate()
