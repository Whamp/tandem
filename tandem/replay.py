"""Render a saved demonstration at its original pace, with shortcuts and pointer marks."""

import argparse
import base64
import io
import json
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


def replay(data, path):
    events = data["events"]
    frames = [e for e in events if e["kind"] == "frame"]
    if not frames:
        raise ValueError("No frames in demonstration")
    start = max(0, frames[0]["ms"])
    command = [
        "ffmpeg",
        "-loglevel",
        "error",
        "-n",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "1280x768",
        "-r",
        "10",
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(path),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        assert encoder.stdin
        i = 0
        current = frames[0]
        mark = None
        with encoder.stdin:
            for t in range(start, data["duration_ms"] + 900, 100):
                while i < len(events) and events[i]["ms"] <= t:
                    event = events[i]
                    i += 1
                    if event["kind"] == "frame":
                        current = event
                    elif event["kind"] in ("shortcut", "down", "up", "scroll", "narration"):
                        mark = event
                image = Image.open(io.BytesIO(base64.b64decode(current["jpeg"])))
                canvas = Image.new("RGB", (1280, 768), "#171b26")
                picture = ImageOps.contain(image, (1280, 720))
                x, y = (1280 - picture.width) // 2, (720 - picture.height) // 2
                canvas.paste(picture, (x, y))
                draw = ImageDraw.Draw(canvas)
                draw.text((18, 731), current["app"], font_size=21, fill="#ffac54")
                if mark and t - mark["ms"] < 1200:
                    text = mark.get("keys") or mark.get("text") or mark.get("button", "") + " " + mark["kind"]
                    draw.text((1260, 731), text, anchor="rt", font_size=21, fill="white")
                    if "cursor" in mark and mark["kind"] == "down":
                        px = x + (mark["cursor"]["x"] - current["at"][0]) * picture.width / current["size"][0]
                        py = y + (mark["cursor"]["y"] - current["at"][1]) * picture.height / current["size"][1]
                        draw.ellipse((px - 14, py - 14, px + 14, py + 14), outline="#ffac54", width=4)
                encoder.stdin.write(canvas.tobytes())
    if encoder.returncode:
        raise RuntimeError("ffmpeg could not render the recording")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    replay(json.loads(args.trace.read_text())["data"], args.output)
