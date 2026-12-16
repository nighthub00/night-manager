"""
Account Activity Monitor process scanning.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
import re
import threading
import time
from typing import Callable

import psutil
import win32api
import win32con
import win32gui
import win32process

from features import roblox_logs


_TRACKER_PATTERN = re.compile(
    r"browsertrackerid[^0-9]{0,32}(\d+)",
    re.IGNORECASE,
)
_PROCESS_CACHE_LOCK = threading.RLock()
_PROCESS_CACHE: dict[int, tuple[float, psutil.Process]] = {}
_PROCESS_CACHE_TIME = 0.0
_VALIDATION_CACHE: dict[tuple[int, float], bool] = {}
# Per process start: does its command line say it is Roblox's tray app (--launch-to-tray)?
_TRAY_CACHE: dict[tuple[int, float], bool] = {}
_PROCESS_CACHE_MAX_AGE = 0.4
_LOG_CACHE_LOCK = threading.RLock()
_LOG_CACHE: dict[str, tuple[int, int, RobloxLogEntry | None]] = {}


@dataclass(frozen=True)
class RobloxLogEntry:
    timestamp: datetime
    path: str
    user_id: str
    browser_tracker_id: str


_LOG_EARLY_TOLERANCE_SEC = 2.0


def _get_user_id_from_pid(
    pid: int,
    used_logs: set[str] | None = None,
) -> str | None:
    entry = _get_log_entry_from_pid(pid, used_logs)
    return entry.user_id if entry else None


def open_log_for_pid(pid: int, create_time: float) -> str:
    """The Player log this client holds open, asked of the log files (no handle on Roblox)."""
    for path, _ in roblox_logs.player_logs(since=create_time - 5.0):
        if pid in roblox_logs.pids_using_file(path):
            return path
    return ""


def _get_log_entry_from_pid(
    pid: int,
    used_logs: set[str] | None = None,
) -> RobloxLogEntry | None:
    try:
        proc = psutil.Process(pid)
        create_utc = datetime.fromtimestamp(
            proc.create_time(),
            tz=timezone.utc,
        ).replace(tzinfo=None)

        # Exact: the log the client itself has open. Until it has written its user id
        # there's nothing to match yet, which beats guessing from timestamps.
        own_log = open_log_for_pid(pid, proc.create_time())
        if own_log:
            own_norm = os.path.normcase(own_log)
            for entry in get_roblox_log_entries(
                earliest_time=create_utc - timedelta(seconds=_LOG_EARLY_TOLERANCE_SEC),
            ):
                if os.path.normcase(entry.path) == own_norm:
                    if used_logs is not None:
                        used_logs.add(entry.path)
                    return entry
            return None

        # Log names carry whole seconds, so a log opened in the same second the
        # process started can be stamped slightly before its sub-second create time.
        entries = get_roblox_log_entries(
            earliest_time=create_utc - timedelta(seconds=_LOG_EARLY_TOLERANCE_SEC),
            latest_time=create_utc + timedelta(seconds=60),
        )
        candidates: list[tuple[float, RobloxLogEntry]] = []
        for entry in entries:
            diff = (entry.timestamp - create_utc).total_seconds()
            if -_LOG_EARLY_TOLERANCE_SEC <= diff <= 60:
                candidates.append((abs(diff), entry))

        candidates.sort(key=lambda item: item[0])
        for _, entry in candidates:
            if used_logs is not None and entry.path in used_logs:
                continue
            if used_logs is not None:
                used_logs.add(entry.path)
            return entry
    except (
        OSError,
        psutil.NoSuchProcess,
        psutil.AccessDenied,
        psutil.ZombieProcess,
    ):
        return None
    except Exception:
        return None
    return None


def get_roblox_log_entries(
    earliest_time: datetime | None = None,
    latest_time: datetime | None = None,
) -> list[RobloxLogEntry]:
    logs_dir = os.path.join(
        os.getenv("LOCALAPPDATA", ""),
        "Roblox",
        "logs",
    )
    if not os.path.isdir(logs_dir):
        return []

    entries: list[RobloxLogEntry] = []
    try:
        filenames = os.listdir(logs_dir)
    except OSError:
        return entries

    current_paths: set[str] = set()
    for filename in filenames:
        if not filename.endswith("_last.log") or "_CrashHandler_" in filename:
            continue
        match = re.search(r"(\d{8}T\d{6}Z)", filename)
        if not match:
            continue
        log_path = os.path.join(logs_dir, filename)
        current_paths.add(log_path)
        try:
            log_time = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ")
            if earliest_time is not None and log_time < earliest_time:
                continue
            if latest_time is not None and log_time > latest_time:
                continue
            stat_result = os.stat(log_path)
            cache_key = (stat_result.st_mtime_ns, stat_result.st_size)
            with _LOG_CACHE_LOCK:
                cached = _LOG_CACHE.get(log_path)
            if cached is not None and cached[:2] == cache_key:
                entry = cached[2]
                if entry is not None:
                    entries.append(entry)
                continue

            with open(
                log_path,
                "r",
                encoding="utf-8",
                errors="ignore",
            ) as handle:
                content = handle.read(50_000)
            entry = None
            content_lower = content.lower()
            if "userid:" not in content_lower:
                with _LOG_CACHE_LOCK:
                    _LOG_CACHE[log_path] = (*cache_key, None)
                continue
            user_id = content_lower.split("userid:", 1)[1].split(",", 1)[0].strip()
            if user_id.isdigit():
                tracker_match = _TRACKER_PATTERN.search(content)
                browser_tracker_id = (
                    tracker_match.group(1)
                    if tracker_match
                    else ""
                )
                entry = RobloxLogEntry(
                    timestamp=log_time,
                    path=log_path,
                    user_id=user_id,
                    browser_tracker_id=browser_tracker_id,
                )
                entries.append(entry)
            with _LOG_CACHE_LOCK:
                _LOG_CACHE[log_path] = (*cache_key, entry)
        except (OSError, UnicodeError, ValueError):
            continue

    with _LOG_CACHE_LOCK:
        stale_paths = set(_LOG_CACHE) - current_paths
        for path in stale_paths:
            _LOG_CACHE.pop(path, None)

    if earliest_time is not None:
        entries = [entry for entry in entries if entry.timestamp >= earliest_time]
    if latest_time is not None:
        entries = [entry for entry in entries if entry.timestamp <= latest_time]

    entries.sort(key=lambda entry: (entry.timestamp, entry.path))
    return entries


def _get_exe_description(pid: int) -> str:
    try:
        process = psutil.Process(pid)
        executable = process.exe()
        translations = win32api.GetFileVersionInfo(
            executable,
            r"\VarFileInfo\Translation",
        )
        if not translations:
            return ""
        lang, codepage = translations[0]
        key = (
            f"\\StringFileInfo\\{lang:04X}{codepage:04X}"
            "\\FileDescription"
        )
        return win32api.GetFileVersionInfo(executable, key) or ""
    except Exception:
        return ""


def is_valid_roblox_game_client(
    pid: int,
    process_name_lower: str | None = None,
) -> bool:
    try:
        if process_name_lower is None:
            try:
                process_name_lower = psutil.Process(pid).name().lower()
            except Exception:
                return False

        if process_name_lower != "robloxplayerbeta.exe":
            return False

        try:
            create_time = float(psutil.Process(pid).create_time())
        except Exception:
            return False
        cache_key = (pid, create_time)
        with _PROCESS_CACHE_LOCK:
            cached = _VALIDATION_CACHE.get(cache_key)
        if cached is not None:
            return cached

        description = _get_exe_description(pid)
        if description:
            valid = "roblox" in description.lower()
        else:
            valid = True
        with _PROCESS_CACHE_LOCK:
            _VALIDATION_CACHE[cache_key] = valid
        return valid
    except Exception:
        return process_name_lower == "robloxplayerbeta.exe" if process_name_lower else False


def _is_tray_app(process: psutil.Process, key: tuple[int, float]) -> bool:
    """RobloxPlayerBeta.exe --launch-to-tray: Roblox's system tray app, left behind when a
    game window closes. Read once per process; an unreadable command line counts as a client."""
    with _PROCESS_CACHE_LOCK:
        cached = _TRAY_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        args = [str(arg).lower() for arg in process.cmdline()]
        tray = "--launch-to-tray" in args
    except (OSError, psutil.Error):
        tray = False
    with _PROCESS_CACHE_LOCK:
        _TRAY_CACHE[key] = tray
    return tray


def tray_apps() -> dict[int, tuple[float, psutil.Process]]:
    """Roblox tray apps (no game client) with no window shown: what close_tray_apps ends."""
    get_roblox_processes(force=True)
    with _PROCESS_CACHE_LOCK:
        keys = [key for key, tray in _TRAY_CACHE.items() if tray]
        live = dict(_PROCESS_CACHE)
    found: dict[int, tuple[float, psutil.Process]] = {}
    for pid, create_time in keys:
        if pid in live or pid in _EXCLUDED_PIDS:
            continue
        try:
            process = psutil.Process(pid)
            if abs(process.create_time() - create_time) > 0.01:
                continue
        except (OSError, psutil.Error):
            continue
        found[pid] = (create_time, process)
    return found


def close_tray_apps(min_age: float = 10.0, wait: float = 0.0) -> int:
    """Ends the Roblox tray apps a closed client leaves behind (about 150 MB each; with
    several clients one is left per close). Never a game client or one with a window.
    wait: seconds to wait for them to exit. A kill only asks Windows to end the process,
    so a caller that checks right after (Multi Roblox at start-up, when Roblox's own
    --launch-to-tray autostart is still up) must wait or it still sees the tray app."""
    closed = 0
    killed: list[psutil.Process] = []
    now = time.time()
    for pid, (create_time, process) in tray_apps().items():
        if now - create_time < min_age:
            continue
        try:
            process.kill()
            closed += 1
            killed.append(process)
        except (OSError, psutil.Error):
            continue
    if killed and wait > 0:
        try:
            psutil.wait_procs(killed, timeout=wait)
        except (OSError, psutil.Error):
            pass
    if closed:
        print(f"[INFO] Closed {closed} Roblox tray app(s) left behind by closed clients")
    return closed


def _shown_window(hwnd: int) -> bool:
    try:
        return bool(
            win32gui.IsWindowVisible(hwnd)
            and not win32gui.GetWindow(hwnd, win32con.GW_OWNER)
            and (win32gui.GetWindowText(hwnd) or "").strip()
        )
    except Exception:
        return False


_EXCLUDED_PIDS: set[int] = set()


def exclude_pid(pid: int) -> None:
    """Hides a Roblox process from every client feature (the Account Creator's Roblox app
    is not a game client: no tracking, tiling, anti-AFK or crash alerts for it)."""
    with _PROCESS_CACHE_LOCK:
        _EXCLUDED_PIDS.add(int(pid))
        _PROCESS_CACHE.pop(int(pid), None)


def include_pid(pid: int) -> None:
    with _PROCESS_CACHE_LOCK:
        _EXCLUDED_PIDS.discard(int(pid))


def get_roblox_processes(
    force: bool = False,
    max_age: float = _PROCESS_CACHE_MAX_AGE,
) -> dict[int, tuple[float, psutil.Process]]:
    global _PROCESS_CACHE
    global _PROCESS_CACHE_TIME
    now = time.monotonic()
    with _PROCESS_CACHE_LOCK:
        if (
            not force
            and _PROCESS_CACHE_TIME
            and now - _PROCESS_CACHE_TIME <= max(0.0, max_age)
        ):
            return dict(_PROCESS_CACHE)

    processes: dict[int, tuple[float, psutil.Process]] = {}
    tray: dict[int, tuple[float, psutil.Process]] = {}
    try:
        # Only the name for every process (cheap); the start time, which costs a few ms
        # per process on Windows, is read for Roblox clients alone.
        process_iter = psutil.process_iter(["pid", "name"])
        for process in process_iter:
            try:
                process_name = (process.info.get("name") or "").lower()
                if process_name != "robloxplayerbeta.exe":
                    continue

                pid = int(process.info["pid"])
                if pid in _EXCLUDED_PIDS:
                    continue
                if not is_valid_roblox_game_client(pid, process_name):
                    continue

                create_time = float(process.create_time())
                if _is_tray_app(process, (pid, create_time)):
                    tray[pid] = (create_time, process)
                    continue
                processes[pid] = (create_time, process)
            except (
                OSError,
                psutil.NoSuchProcess,
                psutil.AccessDenied,
                psutil.ZombieProcess,
            ):
                continue
    except (
        OSError,
        psutil.NoSuchProcess,
        psutil.AccessDenied,
        psutil.ZombieProcess,
    ):
        pass
    if tray:
        # Roblox's tray app (started when a game window closes) is no client, unless it
        # has opened a real window, in case Roblox ever plays a game in it.
        tray_windows = get_windows_by_pid(set(tray))
        for pid, value in tray.items():
            if any(_shown_window(hwnd) for hwnd in tray_windows.get(pid, [])):
                processes[pid] = value
    live_keys = {(pid, value[0]) for pid, value in processes.items()}
    with _PROCESS_CACHE_LOCK:
        seen = live_keys | {(pid, value[0]) for pid, value in tray.items()}
        for key in [k for k in _TRAY_CACHE if k not in seen]:
            _TRAY_CACHE.pop(key, None)
        _VALIDATION_CACHE.clear()
        for key in live_keys:
            _VALIDATION_CACHE[key] = True
        _PROCESS_CACHE = dict(processes)
        _PROCESS_CACHE_TIME = time.monotonic()
        return dict(_PROCESS_CACHE)


def get_windows_by_pid(
    pids: set[int] | None = None,
) -> dict[int, list[int]]:
    target_pids = set(pids) if pids is not None else set(get_roblox_processes())
    windows: dict[int, list[int]] = {pid: [] for pid in target_pids}
    if not target_pids:
        return windows

    def _callback(hwnd, _):
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid in target_pids:
                windows[pid].append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_callback, None)
    except Exception:
        pass
    return windows


def _get_roblox_processes() -> dict[int, tuple[float, psutil.Process]]:
    return get_roblox_processes()


def _build_uid_map(manager) -> dict[str, str]:
    result: dict[str, str] = {}
    accounts_lock = getattr(manager, "_accounts_lock", None)
    if accounts_lock is not None:
        with accounts_lock:
            accounts = list(manager.accounts.items())
    else:
        accounts = list(manager.accounts.items())

    for username, data in accounts:
        if not isinstance(data, dict):
            continue
        user_id = str(data.get("user_id", "") or "")
        if user_id and user_id != "0":
            result[user_id] = username
    return result


class PresenceScanner:
    def __init__(
        self,
        manager,
        on_update: Callable[[dict[str, dict]], None],
        interval_sec: int = 5,
    ):
        self._manager = manager
        self._on_update = on_update
        self._interval = max(5, int(interval_sec))
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pid_uid_cache: dict[int, tuple[float, str, str]] = {} # pid -> (create_time, user_id, log_path)
        self._process_cache: dict[int, tuple[float, psutil.Process]] = {}
        self._logical_cpu_count = max(1, psutil.cpu_count() or 1)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="AccountActivityMonitor",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        thread = self._thread
        self._thread = None
        if thread and thread.is_alive():
            thread.join(timeout=1.5)
        self._pid_uid_cache.clear()
        self._process_cache.clear()

    def _run(self) -> None:
        while not self._stop_evt.is_set():
            self._do_scan()
            if self._stop_evt.wait(self._interval):
                break

    def _resolve_pid_user_id(
        self,
        pid: int,
        create_time: float,
        used_logs: set[str],
    ) -> str | None:
        cached = self._pid_uid_cache.get(pid)
        if cached is not None and cached[0] == create_time:
            return cached[1]

        entry = _get_log_entry_from_pid(pid, used_logs)
        if entry:
            self._pid_uid_cache[pid] = (create_time, entry.user_id, entry.path)
            return entry.user_id
        return None

    def _do_scan(self) -> None:
        try:
            discovered_processes = get_roblox_processes()
            current_pids = set(discovered_processes)
            self._pid_uid_cache = {
                pid: value
                for pid, value in self._pid_uid_cache.items()
                if pid in current_pids
                and value[0] == discovered_processes[pid][0]
            }
            self._process_cache = {
                pid: value
                for pid, value in self._process_cache.items()
                if pid in current_pids
                and value[0] == discovered_processes[pid][0]
            }

            current_processes: dict[int, tuple[float, psutil.Process]] = {}
            for pid, (create_time, discovered_process) in discovered_processes.items():
                cached = self._process_cache.get(pid)
                if cached is None:
                    cached = (create_time, discovered_process)
                    self._process_cache[pid] = cached
                current_processes[pid] = cached

            uid_map = _build_uid_map(self._manager)
            if not uid_map:
                self._on_update({})
                return

            # Logs owned by processes resolved in earlier scans stay claimed, or a
            # client launched shortly after could pick up another account's log.
            used_logs: set[str] = {value[2] for value in self._pid_uid_cache.values()}
            matched_processes: list[tuple[str, psutil.Process]] = []
            for pid in sorted(current_processes, key=lambda p: current_processes[p][0]):
                create_time, process = current_processes[pid]
                user_id = self._resolve_pid_user_id(
                    pid,
                    create_time,
                    used_logs,
                )
                username = uid_map.get(user_id or "")
                if username:
                    matched_processes.append((username, process))

            aggregates: dict[str, dict] = {}
            for username, process in matched_processes:
                entry = aggregates.setdefault(username, {
                    "pids": [],
                    "ram_mb": 0.0,
                    "cpu_percent": 0.0,
                    "ram_available": False,
                    "cpu_available": False,
                })
                try:
                    entry["pids"].append(process.pid)
                    entry["ram_mb"] += process.memory_info().rss / 1024 / 1024
                    entry["ram_available"] = True
                except (
                    OSError,
                    psutil.NoSuchProcess,
                    psutil.AccessDenied,
                    psutil.ZombieProcess,
                ):
                    pass
                try:
                    entry["cpu_percent"] += max(
                        0.0,
                        float(process.cpu_percent(interval=None)),
                    )
                    entry["cpu_available"] = True
                except (
                    OSError,
                    psutil.NoSuchProcess,
                    psutil.AccessDenied,
                    psutil.ZombieProcess,
                ):
                    pass

            snapshot: dict[str, dict] = {}
            for username, entry in aggregates.items():
                entry["cpu_percent"] = min(
                    100.0,
                    entry["cpu_percent"] / self._logical_cpu_count,
                )
                snapshot[username] = entry

            try:
                self._on_update(snapshot)
            except Exception:
                pass
        except Exception as exc:
            print(
                f"[ERROR] Account Activity Monitor scan failed: "
                f"{type(exc).__name__}: {exc}"
            )
