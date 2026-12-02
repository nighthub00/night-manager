"""
Client layout: keeps Roblox client windows in an automatic grid, or at spots saved per
account, and puts them back when something (Roblox, Anti-AFK, a stray drag) moves them.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import threading
import time
from typing import Callable

import win32gui

import features.window_grid as window_grid


MODES = ("off", "auto", "manual")
ORDERS = ("launch", "name")
Rect = tuple[int, int, int, int]

# A window this close to its spot counts as in place (DWM frame rounding).
TOLERANCE = 2
# After a client starts or ends, every window is put back for this long even without
# "keep in place": Roblox sizes its own window a few times while it loads.
SETTLE_SECONDS = 20.0
# While the left button is down the user may be dragging a window: never pull it away.
_VK_LBUTTON = 0x01
_user32 = ctypes.windll.user32


def slot_key(username: str) -> str:
    return str(username or "").strip().lower()


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _rect(value) -> list[int] | None:
    """A saved [x, y, width, height], or None when it isn't one."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        return [int(v) for v in value]
    except (TypeError, ValueError):
        return None


@dataclass
class LayoutSettings:
    mode: str = "off"
    lock: bool = True
    monitor: int = 0
    order: str = "launch"
    columns: int = 0
    max_width: int = 0
    max_height: int = 0
    gap: int = 4
    slots: dict[str, list[int]] = field(default_factory=dict)

    @classmethod
    def from_ui(cls, settings: dict) -> "LayoutSettings":
        mode = str(settings.get("client_layout_mode", "off") or "off")
        order = str(settings.get("client_layout_order", "launch") or "launch")
        slots = settings.get("client_layout_slots") or {}
        clean = {}
        if isinstance(slots, dict):
            for name, rect in slots.items():
                rect = _rect(rect)
                if rect is not None:
                    clean[str(name)] = rect
        return cls(
            mode=mode if mode in MODES else "off",
            lock=bool(settings.get("client_layout_lock", True)),
            monitor=max(0, _int(settings.get("client_layout_monitor", 0))),
            order=order if order in ORDERS else "launch",
            columns=max(0, _int(settings.get("client_layout_columns", 0))),
            max_width=max(0, _int(settings.get("window_grid_max_width", 0))),
            max_height=max(0, _int(settings.get("window_grid_max_height", 0))),
            slots=clean,
        )


def work_area(index: int, areas: list[Rect] | None = None) -> Rect:
    areas = areas if areas is not None else window_grid.monitor_work_areas()
    if not areas:
        return (0, 0, 1920, 1040)
    return areas[index] if 0 <= index < len(areas) else areas[0]


def ordered(clients: list[dict], order: str) -> list[dict]:
    if order == "name":
        return sorted(
            clients,
            key=lambda c: (slot_key(c.get("username")) or "~", float(c.get("create_time") or 0)),
        )
    return sorted(clients, key=lambda c: float(c.get("create_time") or 0))


def plan(clients: list[dict], settings: LayoutSettings, areas: list[Rect] | None = None) -> dict[int, Rect]:
    """hwnd -> the frame it belongs in, for the clients given (each needs a window)."""
    clients = [c for c in clients if int(c.get("hwnd") or 0)]
    if settings.mode == "auto":
        clients = ordered(clients, settings.order)
        rects, _columns, _rows = window_grid.grid_rects(
            len(clients),
            work_area(settings.monitor, areas),
            settings.max_width,
            settings.max_height,
            settings.gap,
            settings.columns,
        )
        return {int(c["hwnd"]): rect for c, rect in zip(clients, rects)}
    if settings.mode == "manual":
        targets = {}
        for client in clients:
            rect = settings.slots.get(slot_key(client.get("username")))
            if rect and rect[2] > 0 and rect[3] > 0:
                targets[int(client["hwnd"])] = tuple(rect)
        return targets
    return {}


def close_enough(a: Rect, b: Rect, tolerance: int = TOLERANCE) -> bool:
    return all(abs(int(x) - int(y)) <= tolerance for x, y in zip(a, b))


def window_state(hwnd: int) -> str:
    """"gone", "hidden", "minimized", "maximized" or "normal"."""
    try:
        if not win32gui.IsWindow(hwnd):
            return "gone"
        if not win32gui.IsWindowVisible(hwnd):
            return "hidden"
        if win32gui.IsIconic(hwnd):
            return "minimized"
        if _user32.IsZoomed(hwnd):
            return "maximized"
        return "normal"
    except Exception:
        return "gone"


def capture(clients: list[dict]) -> dict[str, list[int]]:
    """Where each signed-in client's window is now, by account (for a manual layout)."""
    spots = {}
    for client in clients:
        hwnd = int(client.get("hwnd") or 0)
        name = slot_key(client.get("username"))
        if not hwnd or not name or window_state(hwnd) != "normal":
            continue
        try:
            spots[name] = list(window_grid.frame_rect(hwnd))
        except Exception:
            pass
    return spots


class LayoutEngine:
    """Feeds on the client tracker's updates (GUI thread) and moves windows on a worker."""

    def __init__(self, busy: Callable[[], bool] = lambda: False):
        self._busy_check = busy
        self._members: frozenset[int] = frozenset()
        self._settle_until = 0.0
        self._paused_until = 0.0
        self._worker: threading.Thread | None = None
        self.last_moves = 0

    def pause(self, seconds: float) -> None:
        self._paused_until = max(self._paused_until, time.monotonic() + seconds)

    def resettle(self) -> None:
        self._settle_until = time.monotonic() + SETTLE_SECONDS

    def _user_dragging(self) -> bool:
        return bool(_user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)

    def pending(self, clients: list[dict], settings: LayoutSettings, force: bool = False) -> list[tuple[int, Rect]]:
        """The moves due now: (hwnd, frame) pairs."""
        usable = []
        states = {}
        for client in clients:
            hwnd = int(client.get("hwnd") or 0)
            if not hwnd or client.get("hung"):
                continue
            state = window_state(hwnd)
            if state in ("gone", "hidden"):
                continue
            states[hwnd] = state
            usable.append(client)
        members = frozenset(states)
        now = time.monotonic()
        if members != self._members:
            self._members = members
            self._settle_until = now + SETTLE_SECONDS
        if settings.mode == "off":
            return []
        if not force:
            if now < self._paused_until or self._busy_check() or self._user_dragging():
                return []
            if not settings.lock and now >= self._settle_until:
                return []
        moves = []
        for hwnd, rect in plan(usable, settings).items():
            state = states.get(hwnd)
            # A minimized client keeps its spot; a maximized one is the user's choice
            # unless they asked for the layout outright.
            if state == "minimized" or (state == "maximized" and not force):
                continue
            try:
                if state == "normal" and close_enough(window_grid.frame_rect(hwnd), rect):
                    continue
            except Exception:
                continue
            moves.append((hwnd, rect))
        return moves

    def tick(self, clients: list[dict], settings: LayoutSettings, force: bool = False) -> int:
        if self._worker is not None and self._worker.is_alive():
            return 0
        moves = self.pending(clients, settings, force)
        self.last_moves = len(moves)
        if moves:
            self._worker = threading.Thread(
                target=self._apply, args=(moves,), daemon=True, name="client-layout"
            )
            self._worker.start()
        return len(moves)

    @staticmethod
    def _apply(moves: list[tuple[int, Rect]]) -> None:
        for hwnd, rect in moves:
            try:
                window_grid.place_frame(hwnd, rect)
            except Exception as exc:
                print(f"[Layout] Couldn't move window 0x{hwnd:08X}: {exc}")
