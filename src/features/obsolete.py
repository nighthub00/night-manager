"""
features/obsolete.py
Leftovers of features NIGHT MANAGER no longer has, removed once at startup: the Daily Claim
databases and its settings (removed in 1.3.0). Touches nothing else.
"""

from __future__ import annotations

import os

import features.settings_store as settings_store
from utils.app_paths import get_data_dir

FILES = ("daily_claim.sqlite3", "daily_claim_simulation.sqlite3")
SETTING_PREFIXES = ("daily_claim",)


def clean() -> int:
    """Removes the leftovers; returns how many things went."""
    removed = 0
    folder = get_data_dir()
    for name in FILES:
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = os.path.join(folder, name + suffix)
            try:
                os.remove(path)
                removed += 1
            except FileNotFoundError:
                pass
            except OSError as exc:
                print(f"[WARNING] Could not remove old {name + suffix}: {exc}")
    settings = settings_store.load()
    stale = [key for key in settings if key.startswith(SETTING_PREFIXES)]
    if stale:
        for key in stale:
            settings.pop(key, None)
        settings_store.replace(settings)
        removed += len(stale)
    if removed:
        print(f"[INFO] Removed {removed} leftover(s) of the old Daily Claim feature")
    return removed
