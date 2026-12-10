"""
features/outage.py
When 3 or more accounts drop within 30 seconds for connection-type reasons, it is treated as an
outage (Roblox or the PC's connection is down), not as 3 separate problems:

- one console line, one activity line and one Discord message instead of one per account
  (per-client disconnect alerts are held while it lasts);
- Auto-Rejoin waits longer between tries (1, 2, 5, then 10 min) and ignores its retry limit and
  crash breaker for up to 12 hours, so clients come back by themselves once Roblox does;
- the first client that gets into a game again ends it, with one "back after N min" line.

After RoALT (MIT, github.com/inspectsoftware/RoALT, instances/rejoin.rs).
"""

from __future__ import annotations

import threading
import time
from collections import deque

WAVE_K = 3
WAVE_WINDOW = 30.0
OUTAGE_MAX = 12 * 3600.0
_WAITS = (60.0, 120.0, 300.0, 600.0)

_LOCK = threading.Lock()
_drops: deque[tuple[float, str]] = deque()
_since: float | None = None    # epoch seconds the outage started


def wave(drops: deque[tuple[float, str]], now: float) -> int:
    """Distinct accounts dropped within WAVE_WINDOW of `now` (older drops are forgotten)."""
    while drops and now - drops[0][0] > WAVE_WINDOW:
        drops.popleft()
    return len({account for _, account in drops})


def active() -> bool:
    """An outage is on (one that has lasted OUTAGE_MAX ends by itself)."""
    global _since
    with _LOCK:
        if _since is not None and time.time() - _since >= OUTAGE_MAX:
            _since = None
            _drops.clear()
        return _since is not None


def since() -> float | None:
    with _LOCK:
        return _since


def wait_for(tries: int) -> float:
    """Seconds between relaunch tries while an outage lasts."""
    return _WAITS[min(max(0, tries), len(_WAITS) - 1)]


def expired() -> bool:
    """True once an outage has lasted OUTAGE_MAX: then retries stop like normal ones."""
    with _LOCK:
        return _since is not None and time.time() - _since >= OUTAGE_MAX


def note_drop(account: str) -> bool:
    """One account dropped for a connection-type reason. True when this drop starts an outage."""
    global _since
    now = time.time()
    with _LOCK:
        _drops.append((now, account or "?"))
        count = wave(_drops, now)
        if _since is not None or count < WAVE_K:
            return False
        _since = now
    _announce_start(count)
    return True


def got_through() -> None:
    """A client got into a game again: the outage, if any, is over."""
    global _since
    with _LOCK:
        started = _since
        if started is None:
            return
        _since = None
        _drops.clear()
    minutes = max(0, int((time.time() - started) // 60))
    print(f"[INFO] Outage over after {minutes} min: clients are coming back")
    from features import activity_log, discord_alerts

    activity_log.record("recovered", "", f"after {minutes} min")
    discord_alerts.notify("recovered", "", f"Back after {minutes} min: clients are coming back.")


def reset() -> None:
    """Forget everything (tests, or every client stopped)."""
    global _since
    with _LOCK:
        _since = None
        _drops.clear()


def _announce_start(count: int) -> None:
    print(
        f"[WARNING] Outage: {count} accounts dropped within {int(WAVE_WINDOW)} s. Roblox or the "
        f"connection seems to be down; Auto-Rejoin waits and keeps trying for up to "
        f"{int(OUTAGE_MAX // 3600)} h"
    )
    from features import activity_log, discord_alerts

    activity_log.record("outage", "", f"{count} accounts dropped at once")
    discord_alerts.notify(
        "outage", "",
        f"{count} clients dropped at once: Roblox or the connection seems to be down. "
        "NIGHT MANAGER waits and brings them back.",
    )
