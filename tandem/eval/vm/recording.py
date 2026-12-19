"""Optional real-time recording of the isolated guest display, with transcript timestamps."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from io import BufferedRWPair
from pathlib import Path
from time import perf_counter

from tandem.eval.vm.host import read_display

FPS = 24


async def sample_display(
    qmp: BufferedRWPair, folder: Path, pipe: asyncio.StreamWriter, start: float, finished: asyncio.Event
) -> None:
    """Hold the last frame across slow captures. Never speed up a busy guest."""
    written = 0
    previous = b""
    while not finished.is_set():
        pixels = read_display(qmp, folder).tobytes()
        due = int((perf_counter() - start) * FPS) + 1
        while written < due:
            pipe.write(previous if previous and written + 1 < due else pixels)
            await pipe.drain()
            written += 1
        previous = pixels
        await asyncio.sleep(max(0, start + written / FPS - perf_counter()))


@asynccontextmanager
async def record_desktop(
    folder: Path, qmp: BufferedRWPair, *, enabled: bool
) -> AsyncGenerator[Callable[[], int] | None, None]:
    """Return a clock for matching request starts to video frames, or skip recording."""
    if not enabled:
        yield None
        return
    width, height = read_display(qmp, folder).size
    encoder = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-framerate",
        str(FPS),
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "veryfast",
        "-crf",
        "13",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(folder / "desktop.mp4"),
        stdin=asyncio.subprocess.PIPE,
    )
    assert encoder.stdin is not None
    finished = asyncio.Event()
    start = perf_counter()
    capture = asyncio.create_task(sample_display(qmp, folder, encoder.stdin, start, finished))
    try:
        # Record the resting desktop on both sides of the actual interaction.
        await asyncio.sleep(0.6)
        yield lambda: round(1000 * (perf_counter() - start))
        await asyncio.sleep(1.0)
    finally:
        finished.set()
        try:
            await capture
        finally:
            encoder.stdin.close()
            status = await encoder.wait()
        if status:
            raise RuntimeError(f"ffmpeg exited with status {status}")
