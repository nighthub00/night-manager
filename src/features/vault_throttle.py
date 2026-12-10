"""
features/vault_throttle.py
Slower password guessing at the unlock prompt: after 3 wrong master passwords, each next try
waits longer (5 s, 10 s, 20 s ... up to 5 minutes), also after a restart. The next successful
unlock says how many wrong tries there were.

Kept in AccountManagerData/vault_throttle.json (counts and times only).
"""

from __future__ import annotations

import json
import os
import time

from utils.app_paths import get_data_dir
from utils.atomic_file import write_json_atomic

FREE_TRIES = 3
MAX_WAIT_SECONDS = 300


def _path() -> str:
    return os.path.join(get_data_dir(), "vault_throttle.json")


def _load() -> dict:
    try:
        with open(_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def wait_for(fails: int) -> int:
    if fails < FREE_TRIES:
        return 0
    return min(MAX_WAIT_SECONDS, 5 * 2 ** (fails - FREE_TRIES))


def wait_seconds(now: float | None = None) -> int:
    """Seconds left before the next try is allowed (0 = now)."""
    data = _load()
    fails = int(data.get("fails", 0) or 0)
    last = float(data.get("at", 0) or 0)
    now = time.time() if now is None else now
    return max(0, int(round(last + wait_for(fails) - now)))


def note_fail() -> int:
    data = _load()
    fails = int(data.get("fails", 0) or 0) + 1
    try:
        write_json_atomic(_path(), {"fails": fails, "at": time.time(), "unseen": int(data.get("unseen", 0) or 0) + 1})
    except OSError:
        pass
    return fails


def note_success() -> int:
    """Clears the count; returns how many wrong tries there were since the last unlock."""
    data = _load()
    unseen = int(data.get("unseen", 0) or 0)
    if data:
        try:
            os.remove(_path())
        except OSError:
            pass
    return unseen
