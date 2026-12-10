"""
features/roblox_leftovers.py
Each Roblox client writes a %TEMP%\\Roblox\\ContentProvider_<pid> folder and often leaves it
behind when it closes; with many alts restarting all night they add up. At start, the folders
of clients that are no longer running are deleted. A folder whose PID is still alive is never
touched.

After RoALT (MIT, github.com/inspectsoftware/RoALT, instances/leftovers.rs).
"""

from __future__ import annotations

import os
import shutil
import tempfile

import psutil

_PREFIX = "ContentProvider_"


def folder_pid(name: str) -> int | None:
    if not name.startswith(_PREFIX):
        return None
    digits = name[len(_PREFIX):]
    if not digits or not digits.isascii() or not digits.isdigit() or len(digits) > 10:
        return None
    return int(digits)


def _running_pids() -> set[int] | None:
    # Every live PID counts, not only Roblox-named ones: a folder whose PID is alive is kept
    # whatever runs under it now, so a client under another exe name is never swept.
    try:
        return set(psutil.pids())
    except psutil.Error:
        return None


def _size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def sweep() -> tuple[int, int]:
    """Deletes stale ContentProvider folders. Returns (folders removed, bytes freed)."""
    running = _running_pids()
    if running is None:
        return 0, 0
    base = os.path.join(tempfile.gettempdir(), "Roblox")
    try:
        names = os.listdir(base)
    except OSError:
        return 0, 0
    removed = 0
    freed = 0
    for name in names:
        pid = folder_pid(name)
        if pid is None or pid in running:
            continue
        path = os.path.join(base, name)
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        before = _size(path)
        shutil.rmtree(path, ignore_errors=True)
        if os.path.exists(path):
            freed += max(0, before - _size(path))
        else:
            removed += 1
            freed += before
    if removed or freed:
        print(f"[INFO] Roblox leftovers: {removed} old ContentProvider folder(s) removed, "
              f"{freed / 1048576:.1f} MB freed")
    return removed, freed
