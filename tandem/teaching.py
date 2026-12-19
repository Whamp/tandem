"""Super + Alt + X hands a request back to the user. Only save demonstrations on explicit finish."""

import asyncio
import base64
import json
import os
import socket
import sys
import tempfile
from collections import deque
from contextlib import contextmanager, suppress
from time import monotonic
from uuid import uuid4

from tandem.eval.traces import recording, trace_bucket
from tandem.feedback import latest
from tandem.gestures import cursor, observe_gestures
from tandem.screen import accessible, active_window, screenshot
from tandem.voice_status import voice_status

_UID = os.getuid() if hasattr(os, "getuid") else os.getpid()
ADDRESS = f"\0tandem-teach-{_UID}"
LEARNING = "Learning from you · Super + Alt + X to finish…"


def frame(window, jpeg, **extra):
    return dict(
        t=monotonic(),
        kind="frame",
        app=window["class"],
        window=window["address"],
        at=window["at"],
        size=window["size"],
        jpeg=base64.b64encode(jpeg).decode(),
        **extra,
    )


async def sample(events):
    try:
        window = await active_window()
        (jpeg, _), point = await asyncio.gather(screenshot(window, pointer=True), cursor())
        if (await active_window())["address"] == window["address"]:
            event = frame(window, jpeg, cursor=point)
            previous = events[-1] if events else None
            if (
                previous
                and previous["kind"] == "frame"
                and all(previous.get(k) == event[k] for k in ("jpeg", "cursor", "window", "at", "size"))
            ):
                return
            events.append(event)
    except (ValueError, RuntimeError, OSError) as exc:
        events.append(dict(t=monotonic(), kind="gap", reason=str(exc)))


async def read_controls(events):
    while True:
        with suppress(ValueError, RuntimeError, OSError):
            window = await active_window()
            elements = await accessible(window)
            controls = [
                {k: el[k] for k in ("role", "label", "frame", "selected", "enabled", "focused", "actions") if k in el}
                for el in elements
                if not el.get("is_password") and el.get("label")
            ]
            if any(el.get("is_password") and el.get("focused") for el in elements):
                events.append(dict(t=monotonic(), kind="password", window=window["address"]))
            if controls:
                events.append(dict(t=monotonic(), kind="controls", window=window["address"], controls=controls))
        await asyncio.sleep(0.6)


def save_demonstration(entry, events, started, duration):
    # A protected field can be detected after an earlier screenshot. Omit the window's images.
    protected = {event["window"] for event in events if event["kind"] == "password"}
    timeline = [
        dict(ms=round((event["t"] - started) * 1000), **{k: v for k, v in event.items() if k != "t"})
        for event in sorted(events, key=lambda event: event["t"])
        if not (event["kind"] == "frame" and event.get("window") in protected)
    ]
    pressed = {}
    for event in timeline:
        if event["kind"] == "down":
            pressed[event["button"]] = event
        elif event["kind"] == "up":
            down = pressed.pop(event["button"], None)
            if down and "cursor" in down and "cursor" in event:
                distance = max(abs(event["cursor"][k] - down["cursor"][k]) for k in ("x", "y"))
                event.update(gesture="drag" if distance > 4 else "click", start_ms=down["ms"], origin=down["cursor"])
    demo_id = uuid4().hex
    with recording("demonstration", trace_id=demo_id, **entry, duration_ms=duration, events=timeline):
        pass
    if entry.get("voice_id"):
        with recording(
            "feedback", **entry, label="failure", note="User demonstrated a correction", demonstration_id=demo_id
        ):
            pass


class Teacher:
    def __init__(self, status, interrupt=lambda: None):
        self.status = status
        self.interrupt = interrupt
        self.history = deque(maxlen=32)
        self.ignored_speech = None
        self.initial = None
        self.voice_id = None
        self.tail = None
        self.task = None
        self.finished = asyncio.Event()
        self.events = []
        self.generation = 0
        self.changed = asyncio.Event()

    def begin_request(self, voice_id):
        self.stop_tail()
        self.history.clear()
        self.ignored_speech = None
        self.initial = None
        self.voice_id = voice_id

    def observe(self, view):
        if view.frame.meta.get("password"):
            self.history.append(dict(t=monotonic(), kind="password", window=view.window["address"]))
            return
        event = frame(view.window, view.frame.jpeg, controls=list(view.table.elements.values()), seq=view.frame.seq)
        if self.initial is None:
            self.initial = event
        else:
            self.history.append(event)

    def stop_tail(self):
        if self.tail:
            self.tail.cancel()
            self.tail = None

    async def after_request(self):
        for _ in range(12):
            await sample(self.history)
            await asyncio.sleep(0.4)

    def toggle(self, topic="", *, discard=False):
        if self.task:
            self.discard = discard
            self.finished.set()
            self.changed.set()
            return
        if discard:
            return
        if not trace_bucket():
            self.status("Trace collection is off")
            return
        self.interrupt()
        self.stop_tail()
        self.generation += 1
        self.status(LEARNING)
        entry = dict(transcript=topic)
        self.events = []
        if not topic and latest().exists():
            entry = json.loads(latest().read_text())
            if entry["voice_id"] == self.voice_id:
                if self.initial:
                    self.events.append(self.initial)
                self.events.extend(self.history)
                if self.ignored_speech:
                    self.events.append(self.ignored_speech)
                    self.ignored_speech = None
            if entry.get("outcome") == "pending":
                entry["outcome"] = "interrupted"
        self.finished.clear()
        self.discard = False
        self.task = asyncio.create_task(self.record(entry))

    async def record(self, entry):
        started = monotonic()
        changed = self.changed
        controls = asyncio.create_task(read_controls(self.events))
        try:
            with observe_gestures(self.events, changed):
                while not self.finished.is_set():
                    if monotonic() - started >= 120:
                        self.status("Demonstration timed out · discarded")
                        return
                    self.status(LEARNING)
                    changed.clear()
                    await sample(self.events)
                    with suppress(TimeoutError):
                        await asyncio.wait_for(changed.wait(), 0.25)
            controls.cancel()
            if self.discard:
                self.status("Demonstration discarded")
                return
            await sample(self.events)
            duration = round((monotonic() - started) * 1000)
            asyncio.get_running_loop().run_in_executor(None, save_demonstration, entry, self.events, started, duration)
            self.status(
                "Saving demonstration"
                if any(e["kind"] == "frame" and e["t"] >= started for e in self.events)
                else "Saving actions · no screen captured"
            )
        except (OSError, ImportError) as exc:
            self.status(f"Could not record demonstration · {exc}")
        finally:
            controls.cancel()
            self.generation += 1
            self.task = None
            self.events = []

    @contextmanager
    def shortcuts(self):
        loop = asyncio.get_running_loop()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(ADDRESS)

            def receive():
                msg = sock.recv(4096).decode()
                self.toggle(msg[1:], discard=msg.startswith("-"))

            loop.add_reader(sock.fileno(), receive)
            try:
                yield
            finally:
                loop.remove_reader(sock.fileno())
                self.stop_tail()
                if self.task:
                    self.task.cancel()


async def standalone(topic):
    with tempfile.TemporaryDirectory() as work, voice_status(work, enabled=True, live=False) as status:
        teacher = Teacher(status)
        with teacher.shortcuts():
            teacher.toggle(topic)
            if teacher.task:
                await teacher.task
        await asyncio.sleep(1.3)


if __name__ == "__main__":
    topic = " ".join(sys.argv[1:])
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        try:
            client.sendto(b"-" if topic == "--discard" else b"+" + topic.encode(), ADDRESS)
        except ConnectionRefusedError:
            if topic != "--discard":
                asyncio.run(standalone(topic))
