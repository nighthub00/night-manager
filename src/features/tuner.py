"""
features/tuner.py
Tuner (after RoALT 1.7's tuner, MIT): watches the client you play and, in Act mode, holds
the background clients back while it runs choppy.

Signal: with frame timing on, the played client's 1% low frame rate against a target;
without it, CPU starvation (the whole CPU busy above 90% while the played client wants
more). A choppy reading for 6 s steps the background CPU share down (100% -> 75% -> 50%
-> 25% of normal); 60 s of smooth play steps it back up. Watch mode only reports.
"""

from __future__ import annotations

import threading
import time
from collections import deque

import psutil

import features.settings_store as settings_store

OFF, WATCH, ACT = "off", "watch", "act"
STEPS = (1.0, 0.75, 0.5, 0.25)
CHOPPY_SECONDS = 6
SMOOTH_SECONDS = 60
CPU_BUSY = 90.0

_LOCK = threading.Lock()
_step = 0
_choppy_since = 0.0
_smooth_since = 0.0
_last_reading: dict = {}
_events: deque = deque(maxlen=40)


def mode() -> str:
    value = str(settings_store.get("tuner_mode", OFF) or OFF)
    return value if value in (OFF, WATCH, ACT) else OFF


def factor() -> float:
    """Multiplier for the background CPU share (1.0 = no change)."""
    if mode() != ACT:
        return 1.0
    with _LOCK:
        return STEPS[_step]


def reading() -> dict:
    with _LOCK:
        return dict(_last_reading)


def events() -> list[tuple[float, str]]:
    with _LOCK:
        return list(_events)


def reset() -> None:
    global _step, _choppy_since, _smooth_since
    with _LOCK:
        _step = 0
        _choppy_since = _smooth_since = 0.0
        _last_reading.clear()


def _note(text: str) -> None:
    _events.append((time.time(), text))
    print(f"[INFO] Tuner: {text}")


def judge(played, frames: dict | None, system_cpu: float, target_low: int) -> tuple[bool | None, str]:
    """Whether the played client is choppy right now (None = can't tell), and why."""
    if played is None:
        return None, "no played client"
    if frames and frames.get("fps"):
        low = frames.get("low", 0.0)
        if low < target_low:
            return True, f"1% low {low:.0f} fps (target {target_low})"
        return False, f"1% low {low:.0f} fps"
    if system_cpu >= CPU_BUSY and played.cpu_percent >= 1.0:
        return True, f"CPU {system_cpu:.0f}% busy"
    return False, f"CPU {system_cpu:.0f}%"


def tick(played, frames: dict | None) -> None:
    """Client-tracker step, after the played client is known."""
    global _step, _choppy_since, _smooth_since
    current = mode()
    if current == OFF:
        if _step or _last_reading:
            reset()
        return
    try:
        system_cpu = psutil.cpu_percent(interval=None)
    except (psutil.Error, OSError):
        system_cpu = 0.0
    target = int(settings_store.get("tuner_target_low", 40) or 40)
    choppy, why = judge(played, frames, system_cpu, target)
    now = time.time()
    with _LOCK:
        _last_reading.update({"choppy": choppy, "why": why, "at": now, "step": _step})
        if choppy is None:
            _choppy_since = _smooth_since = 0.0
            return
        if choppy:
            _smooth_since = 0.0
            if not _choppy_since:
                _choppy_since = now
                if current == WATCH:
                    _note(f"choppy: {why}")
            elif now - _choppy_since >= CHOPPY_SECONDS and current == ACT and _step < len(STEPS) - 1:
                _step += 1
                _choppy_since = now
                _note(f"choppy ({why}): background clients down to {int(STEPS[_step] * 100)}% of their share")
        else:
            _choppy_since = 0.0
            if not _smooth_since:
                _smooth_since = now
            elif now - _smooth_since >= SMOOTH_SECONDS and _step > 0:
                _step -= 1
                _smooth_since = now
                _note(f"smooth ({why}): background clients back up to {int(STEPS[_step] * 100)}%")
        _last_reading["step"] = _step
