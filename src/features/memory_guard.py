"""
features/memory_guard.py
Memory guard (after RoALT 1.7, MIT): when the PC's memory stays above a set percent, close
the newest background client before Windows starts paging every client out.

Never closes the client you play, a main account (Full quality), one still loading, or
more than one client a minute. While memory stays within 8 points of the line, Auto-Rejoin
waits before bringing a closed account back (`holding()`), so the guard and Auto-Rejoin
don't take turns opening and closing the same client.
"""

from __future__ import annotations

import threading
import time

import psutil

import features.activity_log as activity_log
import features.settings_store as settings_store

ABOVE_SECONDS = 30      # memory must stay above the line this long
COOLDOWN = 60           # at most one close per minute
HOLD_MARGIN = 8         # Auto-Rejoin waits until memory is this many points below the line

_LOCK = threading.Lock()
_above_since = 0.0
_last_close = 0.0
_closed: list[tuple[float, str]] = []


def limit_percent() -> int:
    return max(0, min(99, int(settings_store.get("memory_guard_percent", 0) or 0)))


def _memory_percent() -> float:
    try:
        return float(psutil.virtual_memory().percent)
    except (psutil.Error, OSError):
        return 0.0


def holding() -> tuple[bool, str]:
    """Whether Auto-Rejoin should wait for memory, and why."""
    limit = limit_percent()
    if not limit:
        return False, ""
    with _LOCK:
        recent = any(time.time() - at < 3600 for at, _ in _closed)
    if not recent:
        return False, ""
    used = _memory_percent()
    if used >= limit - HOLD_MARGIN:
        return True, f"memory guard: memory {used:.0f}% used (waits for {limit - HOLD_MARGIN}%)"
    return False, ""


def pick(clients: list, played_pid: int, exempt: set[str]):
    """The newest client the guard may close, or None."""
    candidates = [
        c for c in clients
        if c.pid != played_pid
        and c.username not in exempt
        and c.state == "in game"
        and not c.closing
    ]
    return max(candidates, key=lambda c: c.create_time, default=None)


def tick(clients: list, played_pid: int, exempt: set[str], close) -> str:
    """Client-tracker step: closes one client if memory has been too high for too long.

    `close(client)` ends the client. Returns the account closed, or "".
    """
    global _above_since, _last_close
    limit = limit_percent()
    now = time.time()
    if not limit or not clients:
        _above_since = 0.0
        return ""
    used = _memory_percent()
    if used < limit:
        _above_since = 0.0
        return ""
    if not _above_since:
        _above_since = now
        return ""
    if now - _above_since < ABOVE_SECONDS or now - _last_close < COOLDOWN:
        return ""
    client = pick(clients, played_pid, exempt)
    if client is None:
        return ""
    name = client.username or f"PID {client.pid}"
    _last_close = now
    _above_since = 0.0
    with _LOCK:
        _closed.append((now, name))
        del _closed[:-50]
    print(f"[WARNING] Memory guard: memory {used:.0f}% used for {ABOVE_SECONDS} s; closing {name}'s client (newest)")
    activity_log.record("guarded", client.username, f"memory guard closed it at {used:.0f}% memory")
    close(client)
    return name
