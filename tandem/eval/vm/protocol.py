"""Line-delimited JSON over a private, buffered host/guest channel."""

import json
from io import BufferedIOBase

from freefall.commands import Command, parse_line


def command_in_view(line: str, context: dict) -> Command | None:
    """Replay the planner's bounds and enabled control IDs, even after focus changes."""
    width, height = context.get("frame_size", (None, None))
    elements = {n: {"enabled": enabled} for n, enabled in context.get("controls", ())}
    cmd = parse_line(line, width=width, height=height, elements=elements)
    return cmd if isinstance(cmd, Command) else None


def send_message(stream: BufferedIOBase, message: dict) -> None:
    """Flush a whole message even when a prompt spans multiple device writes."""
    stream.write(json.dumps(message).encode() + b"\n")
    stream.flush()


def read_message(stream: BufferedIOBase) -> dict:
    """Require one complete object, including the framing newline."""
    line = stream.readline()
    if not line.endswith(b"\n"):
        raise ConnectionError("VM disconnected")
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("Expected a JSON object")
    return message
