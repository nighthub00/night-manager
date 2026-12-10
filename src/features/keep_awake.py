"""
features/keep_awake.py
While Roblox clients run, Windows is asked not to sleep on its idle timer
(SetThreadExecutionState, ES_SYSTEM_REQUIRED; the screen may still turn off). When no client
runs, or the setting "keep_pc_awake" is off, the request is withdrawn.

It also notices when the PC slept anyway (lid closed, Start > Sleep): the client tracker ticks
every 2 seconds, so a gap of over a minute between ticks means the PC was asleep. That is
logged once, with how long, and posted to Discord if wanted.

Runs on the client tracker's thread (a tick hook): the execution state belongs to the thread
that set it, and the tracker thread lives as long as the app.
"""

from __future__ import annotations

import ctypes
import time

import features.settings_store as settings_store

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
_SLEEP_GAP_SECONDS = 60.0

_kernel32 = ctypes.windll.kernel32
_kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
_kernel32.SetThreadExecutionState.restype = ctypes.c_uint32

_held = False
_last_tick: float | None = None
_had_clients = False


def _set(hold: bool) -> None:
    global _held
    if hold == _held:
        return
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if hold else 0)
    if _kernel32.SetThreadExecutionState(flags) == 0:
        print("[WARNING] Windows refused the keep-awake request")
        return
    _held = hold
    print("[INFO] Keeping the PC awake while clients run" if hold else "[INFO] The PC may sleep again")


def tick(clients) -> None:
    """Tracker tick hook."""
    global _last_tick, _had_clients
    now = time.time()
    previous = _last_tick
    _last_tick = now
    if previous is not None and now - previous >= _SLEEP_GAP_SECONDS and _had_clients:
        _on_woke(now - previous)
    _had_clients = bool(clients)
    _set(bool(clients) and bool(settings_store.get("keep_pc_awake", True)))


def release() -> None:
    _set(False)


def _on_woke(gap: float) -> None:
    minutes = max(1, int(gap // 60))
    print(f"[WARNING] The PC was asleep for about {minutes} min while clients ran")
    from features import activity_log, discord_alerts

    activity_log.record("slept", "", f"about {minutes} min")
    discord_alerts.notify(
        "slept", "",
        f"The PC was asleep for about {minutes} min; clients that dropped are brought back now.",
    )
