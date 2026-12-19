"""Continuous, non-blocking desktop perception for Omarchy.

Maintains a live, deduplicated stream of changed window frames and a separate
asynchronous accessibility reader so slow AT-SPI / Cua queries never stall
visual perception or command execution.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageChops

from freefall.elements import ElementTable
from freefall.server.session import Session
from freefall.types import Frame
from tandem import capture as capture_daemon
from tandem import hyprland, screen
from tandem.omarchy import command

DEFAULT_MAX_DIM = 1024
ACTIVE_INTERVAL_S = 0.20
IDLE_INTERVAL_S = 0.45
AX_MIN_INTERVAL_S = 0.60
WINDOWS_MIN_INTERVAL_S = 2.0
PATCH_RADIUS_PX = 12
PATCH_MEAN_DIFF_THRESHOLD = 14.0
SIGNATURE_SIZE = (16, 9)


def _same_window_geometry(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(a.get(k) == b.get(k) for k in ("address", "pid", "at", "size"))


def _changed_rect(prior: Frame, data: bytes, width: int, height: int) -> list[int] | None:
    if (prior.width, prior.height) != (width, height):
        return None
    with Image.open(io.BytesIO(prior.jpeg)) as old, Image.open(io.BytesIO(data)) as new:
        rect = ImageChops.difference(old, new).getbbox()
    if not rect:
        return []
    x, y, right, bottom = rect
    return [x, y, right - x, bottom - y]


def pixel_patch_changed(
    before: Frame,
    after: Frame,
    x: int,
    y: int,
    *,
    radius: int = PATCH_RADIUS_PX,
    threshold: float = PATCH_MEAN_DIFF_THRESHOLD,
) -> bool:
    """Return True if the screen patch around `(x, y)` changed materially between frames.

    Used right before sending a coordinate click/drag to reject clicks when a popup,
    menu, or moving form appeared after the model's screenshot.
    """
    if before is after or before.jpeg == after.jpeg:
        return False
    if not before.jpeg or not after.jpeg:
        return False
    if (before.width, before.height) != (after.width, after.height):
        return True
    left = max(0, x - radius)
    top = max(0, y - radius)
    right = min(before.width, x + radius + 1)
    bottom = min(before.height, y + radius + 1)
    if right <= left or bottom <= top:
        return True
    box = (left, top, right, bottom)
    with Image.open(io.BytesIO(before.jpeg)) as old_img, Image.open(io.BytesIO(after.jpeg)) as new_img:
        old_bytes = old_img.crop(box).convert("RGB").tobytes()
        new_bytes = new_img.crop(box).convert("RGB").tobytes()
    if not old_bytes:
        return False
    mean_diff = sum(abs(a - b) for a, b in zip(old_bytes, new_bytes)) / len(old_bytes)
    return mean_diff >= threshold


def frame_signature(jpeg: bytes) -> bytes:
    """Compute a compact 16x9 grayscale thumbnail signature for visual-distinctness checks."""
    if not jpeg:
        return b""
    with Image.open(io.BytesIO(jpeg)) as img:
        return img.convert("L").resize(SIGNATURE_SIZE, Image.Resampling.BILINEAR).tobytes()


@dataclass(frozen=True)
class EarlierScreen:
    """One distinct earlier screen retained for re-seeding a fresh/rotated planner thread."""

    frame: Frame
    app: str
    signature: bytes


class EarlierScreens:
    """Keeps up to 3 visually distinct non-password screens across apps for context resets.

    At most `from_other_apps` (2) from other apps plus `from_this_app` (1) distinct
    earlier screen from the current app are returned, oldest first.
    """

    def __init__(self, *, limit: int = 6, from_other_apps: int = 2, from_this_app: int = 1) -> None:
        self.limit = limit
        self.from_other_apps = from_other_apps
        self.from_this_app = from_this_app
        self._last: EarlierScreen | None = None
        self._saved: list[EarlierScreen] = []

    @staticmethod
    def _is_distinct(a: bytes, b: bytes) -> bool:
        if len(a) != len(b) or not a:
            return True
        changed_cells = sum(1 for x, y in zip(a, b) if abs(x - y) > 12)
        return changed_cells >= max(1, len(a) // 10)

    def observe(self, frame: Frame, app: str) -> list[EarlierScreen]:
        """Record the newest screen and return the distinct earlier screens worth re-sending."""
        if not frame.jpeg or frame.meta.get("password"):
            self._last = None
            return []
        sig = frame_signature(frame.jpeg)
        if self._last is not None and (self._last.app != app or self._is_distinct(sig, self._last.signature)):
            prev = self._last
            self._saved = [
                s for s in self._saved if not (s.app == prev.app and not self._is_distinct(s.signature, prev.signature))
            ]
            self._saved.append(prev)
            if len(self._saved) > self.limit:
                self._saved = self._saved[-self.limit :]
        self._last = EarlierScreen(frame=frame, app=app, signature=sig)

        others = [i for i, s in enumerate(self._saved) if s.app != app][-self.from_other_apps :]
        own = [i for i, s in enumerate(self._saved) if s.app == app and self._is_distinct(sig, s.signature)][
            -self.from_this_app :
        ]
        chosen = sorted(set(others + own))
        return [self._saved[i] for i in chosen]

    def clear(self) -> None:
        self._last = None
        self._saved.clear()


@dataclass(frozen=True)
class PerceptionStatus:
    """Compact summary of what the watcher currently holds."""

    frame_seq: int
    window_address: str
    window_class: str
    window_title: str
    element_count: int
    password_focused: bool


class ScreenWatcher:
    """Continuously captures changed focused-window frames and async accessibility state."""

    def __init__(
        self,
        session: Session,
        *,
        max_dim: int = DEFAULT_MAX_DIM,
        active_interval_s: float = ACTIVE_INTERVAL_S,
        idle_interval_s: float = IDLE_INTERVAL_S,
        observe: Callable[[screen.Snapshot], None] | None = None,
    ) -> None:
        self.session = session
        self.max_dim = max_dim
        self.active_interval_s = active_interval_s
        self.idle_interval_s = idle_interval_s
        self.observe = observe

        self._view: screen.Snapshot | None = None
        self._windows: list[dict[str, Any]] = []
        self._windows_at: float = -1e9
        self._ax_window: dict[str, Any] | None = None
        self._ax_elements: list[dict[str, Any]] = []
        self._ax_password: bool = False
        self._ax_at: float = -1e9
        self._focus_since: int = 0

        self._active = False
        self._running = False
        self._visual_task: asyncio.Task[None] | None = None
        self._ax_task: asyncio.Task[None] | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._poke_event = asyncio.Event()
        self._ax_event = asyncio.Event()
        self._ax_ready = asyncio.Event()
        self._change_event = asyncio.Event()
        self._sample_lock = asyncio.Lock()

    @property
    def focus_since(self) -> int:
        """Frame sequence when the currently focused window first became active."""
        return self._focus_since

    def set_active(self, active: bool) -> None:
        """Switch between fast active polling and lighter idle polling."""
        changed = active and not self._active
        self._active = active
        if changed:
            self.poke()

    def latest(self) -> screen.Snapshot | None:
        """Return the most recent Snapshot immediately (never blocks on I/O)."""
        return self._view

    def windows(self) -> list[dict[str, Any]]:
        """Return the latest mapped Hyprland window list."""
        return list(self._windows)

    def status(self) -> PerceptionStatus | None:
        """Return a compact description of the latest observed state."""
        view = self._view
        if view is None:
            return None
        return PerceptionStatus(
            frame_seq=view.frame.seq,
            window_address=str(view.window.get("address", "")),
            window_class=str(view.window.get("class", "")),
            window_title=str(view.window.get("title", "")),
            element_count=len(view.table.elements),
            password_focused=bool(view.frame.meta.get("password")),
        )

    def poke(self) -> None:
        """Request an immediate visual capture on the next event-loop turn."""
        self._poke_event.set()

    async def start(self) -> None:
        """Start the background visual, accessibility, and Hyprland event loops."""
        if self._running:
            return
        self._running = True
        self._visual_task = asyncio.create_task(self._visual_loop(), name="tandem-visual-watcher")
        self._ax_task = asyncio.create_task(self._ax_loop(), name="tandem-ax-watcher")
        if hyprland.socket_path(".socket2.sock") is not None:
            self._event_task = asyncio.create_task(self._hypr_event_loop(), name="tandem-hypr-events")

    async def stop(self) -> None:
        """Stop all background capture tasks cleanly."""
        self._running = False
        self._poke_event.set()
        self._ax_event.set()
        self._change_event.set()
        tasks = [t for t in (self._visual_task, self._ax_task, self._event_task) if t is not None]
        self._visual_task = None
        self._ax_task = None
        self._event_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await capture_daemon.close_default_client()

    async def _hypr_event_loop(self) -> None:
        """Wake visual perception immediately when Hyprland reports focus/workspace changes."""
        while self._running:
            with suppress(OSError, RuntimeError, ValueError):
                async for _name, _payload in hyprland.watch_events():
                    if not self._running:
                        return
                    self._windows_at = -1e9
                    self.poke()
            if self._running:
                await asyncio.sleep(0.5)

    async def refresh_now(self, *, refresh_windows: bool = False) -> screen.Snapshot:
        """Capture one visual frame immediately without waiting for Cua accessibility."""
        snap = await self._sample_once(refresh_windows=refresh_windows, force_push=self._view is None)
        if snap is None:
            raise RuntimeError("Could not capture focused window")
        return snap

    async def refresh_windows(self) -> list[dict[str, Any]]:
        """Refresh the list of mapped Hyprland windows."""
        raw = await command("hyprctl", "-j", "clients")
        self._windows = [w for w in self._parse_clients(raw) if w.get("mapped")]
        self._windows_at = self.session.clock.now()
        return list(self._windows)

    @staticmethod
    def _parse_clients(raw: str) -> list[dict[str, Any]]:
        import json

        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []

    async def wait_for_change(self, after_seq: int, timeout_s: float = 0.45) -> screen.Snapshot | None:
        """Poke the visual watcher and wait until a newer changed frame arrives or timeout elapses."""
        self.poke()
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            view = self._view
            if view is not None and view.frame.seq > after_seq:
                return view
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0 or not self._running:
                return self._view
            self._change_event.clear()
            # Re-check after clearing to avoid missed wakeups.
            view = self._view
            if view is not None and view.frame.seq > after_seq:
                return view
            try:
                await asyncio.wait_for(self._change_event.wait(), timeout=min(remaining, 0.12))
            except TimeoutError:
                self.poke()

    async def _visual_loop(self) -> None:
        while self._running:
            self._poke_event.clear()
            with suppress(RuntimeError, OSError, ValueError, KeyError):
                await self._sample_once()
            interval = self.active_interval_s if self._active else self.idle_interval_s
            try:
                await asyncio.wait_for(self._poke_event.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def ready_for_text(self, timeout_s: float = 0.6) -> bool:
        """Wait for the first accessibility result on a new window before OCR."""
        if self._view is None:
            return False
        if self._ax_window is not None and _same_window_geometry(self._view.window, self._ax_window):
            return True
        self._ax_ready.clear()
        self._ax_event.set()
        try:
            await asyncio.wait_for(self._ax_ready.wait(), timeout_s)
        except TimeoutError:
            return False
        return self._ax_window is not None and _same_window_geometry(self._view.window, self._ax_window)

    async def _ax_loop(self) -> None:
        while self._running:
            self._ax_event.clear()
            view = self._view
            if view is not None:
                now = self.session.clock.now()
                window = view.window
                same_ax = self._ax_window is not None and _same_window_geometry(self._ax_window, window)
                if not same_ax or (now - self._ax_at >= AX_MIN_INTERVAL_S):
                    with suppress(RuntimeError, OSError, ValueError, KeyError):
                        elements = await screen.accessible(window)
                        current = self._view
                        if current is not None and _same_window_geometry(current.window, window):
                            self._apply_accessibility(current, window, elements)
                            self._ax_ready.set()
            try:
                await asyncio.wait_for(self._ax_event.wait(), timeout=1.0 if self._active else 2.5)
            except TimeoutError:
                pass

    def _apply_accessibility(
        self,
        current: screen.Snapshot,
        window: dict[str, Any],
        elements: list[dict[str, Any]],
    ) -> None:
        self._ax_window = window
        self._ax_elements = elements
        self._ax_password = any(el.get("is_password") and el.get("focused") for el in elements)
        self._ax_at = self.session.clock.now()
        if self._ax_password:
            current.frame.meta["password"] = True
        table, tokens = screen.controls(window, current.frame, elements)
        if (
            current.table.elements == table.elements
            and current.table.fits(current.frame.width, current.frame.height)
            and current.tokens == tokens
        ):
            return
        self.session.elements.put(table)
        updated = screen.Snapshot(current.window, current.frame, table, tokens)
        self._view = updated
        if self.observe:
            self.observe(updated)

    def _build_table(
        self,
        window: dict[str, Any],
        frame: Frame,
        previous: screen.Snapshot | None,
    ) -> tuple[ElementTable, dict[int, str], bool]:
        if self._ax_window is not None and _same_window_geometry(self._ax_window, window):
            table, tokens = screen.controls(window, frame, self._ax_elements)
            if (
                previous is not None
                and previous.window.get("address") == window.get("address")
                and previous.table.elements == table.elements
                and previous.table.fits(frame.width, frame.height)
            ):
                table = previous.table
                table.frame_seq = frame.seq
            return table, tokens, self._ax_password
        table, tokens = screen.controls(window, frame, [])
        return table, tokens, False

    async def _sample_once(
        self,
        *,
        refresh_windows: bool = False,
        force_push: bool = False,
    ) -> screen.Snapshot | None:
        async with self._sample_lock:
            window = await screen.active_window()
            now = self.session.clock.now()
            data, (width, height) = await screen.screenshot(window, max_dim=self.max_dim)
            current_window = await screen.active_window()
            if current_window.get("address") != window.get("address"):
                window = current_window
                now = self.session.clock.now()
                data, (width, height) = await screen.screenshot(window, max_dim=self.max_dim)
                if (await screen.active_window()).get("address") != window.get("address"):
                    return self._view

            previous = self._view
            window_changed = previous is None or previous.window.get("address") != window.get("address")
            title_changed = previous is None or previous.window.get("title") != window.get("title")
            pixels_changed = previous is None or previous.frame.jpeg != data

            if refresh_windows or window_changed or (now - self._windows_at >= WINDOWS_MIN_INTERVAL_S):
                with suppress(RuntimeError, OSError, ValueError):
                    await self.refresh_windows()

            if not force_push and not window_changed and not title_changed and not pixels_changed:
                return previous

            frame = Frame(
                data,
                width,
                height,
                now,
                changed=pixels_changed or window_changed,
                label=str(window.get("class", "")),
                meta={"captured": now, "window_title": str(window.get("title", ""))},
            )
            if previous is not None and not window_changed:
                if not pixels_changed:
                    frame.meta["changed_rect"] = []
                else:
                    rect = _changed_rect(previous.frame, data, width, height)
                    if rect is not None:
                        frame.meta["changed_rect"] = rect

            self.session.ring.push(frame)
            if window_changed:
                self._focus_since = frame.seq

            table, tokens, password_focused = self._build_table(window, frame, previous)
            if password_focused:
                frame.meta["password"] = True

            self.session.elements.put(table)
            self.session.state["frontmost_app"] = str(window.get("class", ""))
            self.session.target_app = str(window.get("class", ""))

            snap = screen.Snapshot(window, frame, table, tokens)
            self._view = snap
            if self.observe:
                self.observe(snap)
            self._change_event.set()
            self._ax_event.set()
            return snap
