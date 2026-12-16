"""
features/auto_rejoin.py
Core logic for auto-rejoin purposes.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import threading
import time
import random
import psutil
import requests
from typing import Callable, Optional
from classes.roblox_api import RobloxAPI
from features import (
    account_standing, activity_log, client_tracker, disconnect_reasons, discord_alerts, outage,
)
import features.presence as presence_mod
import features.settings_store as settings_store
from utils.app_paths import get_data_dir
from utils.atomic_file import write_json_atomic

_CONFIG_FILE = os.path.join(get_data_dir(), "auto_rejoin.json")
_CONFIG_LOCK = threading.RLock()
_CONFIG_CACHE: dict | None = None
_INTERNET_LOCK = threading.Lock()
_INTERNET_CACHE = (0.0, False)
_PID_UID_LOCK = threading.Lock()
_PID_UID_CACHE: dict[tuple[int, float], tuple[str, str]] = {} # identity -> (user_id, log_path)
_LAUNCH_LOCK = threading.Lock()

RobloxProcessIdentity = tuple[int, float]

def load_configs() -> dict:
    global _CONFIG_CACHE
    with _CONFIG_LOCK:
        if _CONFIG_CACHE is None:
            data = {}
            if os.path.exists(_CONFIG_FILE):
                try:
                    with open(_CONFIG_FILE, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = loaded
                except (OSError, ValueError, TypeError):
                    pass
            _CONFIG_CACHE = data
        # Deep copies: a caller editing a nested config in place must not also edit
        # the cache, or save_configs() would see no change and skip the write.
        return copy.deepcopy(_CONFIG_CACHE)


def save_configs(configs: dict) -> None:
    global _CONFIG_CACHE
    with _CONFIG_LOCK:
        if _CONFIG_CACHE == configs:
            return
        try:
            write_json_atomic(_CONFIG_FILE, configs)
            _CONFIG_CACHE = copy.deepcopy(configs)
        except Exception as e:
            print(f"[ERROR] Auto-Rejoin settings could not be saved: {e}")

def _has_internet(timeout: int = 3) -> bool:
    global _INTERNET_CACHE
    now = time.monotonic()
    with _INTERNET_LOCK:
        checked_at, cached = _INTERNET_CACHE
        if now - checked_at < 10.0:
            return cached
    # Only Roblox is asked: if Roblox can't be reached, a launch can't work either.
    for url in ("https://www.roblox.com/robots.txt",
                "https://apis.roblox.com/"):
        try:
            if requests.get(url, timeout=timeout).status_code < 500:
                with _INTERNET_LOCK:
                    _INTERNET_CACHE = (time.monotonic(), True)
                return True
        except Exception:
            pass
    with _INTERNET_LOCK:
        _INTERNET_CACHE = (time.monotonic(), False)
    return False


def _get_roblox_processes(force: bool = False) -> dict[int, tuple[float, psutil.Process]]:
    return presence_mod.get_roblox_processes(force=force)


def _identity_matches(
    identity: RobloxProcessIdentity,
    processes: dict[int, tuple[float, psutil.Process]] | None = None,
) -> bool:
    if processes is None:
        processes = _get_roblox_processes(force=True)
    pid, create_time = identity
    current = processes.get(pid)
    return bool(current and abs(current[0] - create_time) <= 0.01)


def _terminate_process(
    identity: RobloxProcessIdentity,
    account: str,
    stop_event: threading.Event | None = None,
) -> tuple[bool, str]:
    pid, create_time = identity
    last_detail = ""
    # Ours to close: the tracker must not count it as a crash.
    client_tracker.get_tracker().mark_closing(identity)

    for attempt in range(1, 4):
        processes = _get_roblox_processes(force=True)
        current = processes.get(pid)
        if current is None or abs(current[0] - create_time) > 0.01:
            return True, "Process already exited."

        try:
            result = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=10,
            )
            output = (result.stdout or result.stderr or "").strip()
            last_detail = output[-500:]
            if result.returncode != 0:
                print(
                    f"[Auto-Rejoin] [{account}] taskkill failed for PID {pid} "
                    f"(attempt {attempt}/3, exit {result.returncode})"
                )
                try:
                    process = psutil.Process(pid)
                    if abs(process.create_time() - create_time) <= 0.01:
                        process.kill()
                except (OSError, psutil.Error):
                    pass
        except Exception as exc:
            last_detail = str(exc)
            print(
                f"[Auto-Rejoin] [{account}] Failed to terminate PID {pid} "
                f"(attempt {attempt}/3): {exc}"
            )

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not _identity_matches(identity, _get_roblox_processes(force=True)):
                print(f"[Auto-Rejoin] [{account}] Closed Roblox PID {pid}.")
                return True, "Process closed."
            if stop_event is not None and stop_event.wait(0.25):
                return False, "Auto-Rejoin stopped while closing the process."
            time.sleep(0.25)

    print(
        f"[Auto-Rejoin] [{account}] Could not confirm Roblox PID {pid} closed."
    )
    return False, last_detail or "The process is still running."


def scan_pid_uid_map(
    wanted_user_ids: set[str],
) -> dict[str, set[RobloxProcessIdentity]]:
    current_processes = _get_roblox_processes(force=True)
    current_identities = {
        (pid, process_data[0])
        for pid, process_data in current_processes.items()
    }
    with _PID_UID_LOCK:
        stale = set(_PID_UID_CACHE) - current_identities
        for identity in stale:
            _PID_UID_CACHE.pop(identity, None)

        # Keep logs of already-resolved processes claimed so a newer client
        # can't be matched to another account's log.
        used_logs: set[str] = {path for _, path in _PID_UID_CACHE.values()}
        for identity in sorted(current_identities, key=lambda item: item[1]):
            if identity in _PID_UID_CACHE:
                continue
            entry = presence_mod._get_log_entry_from_pid(identity[0], used_logs)
            if entry:
                _PID_UID_CACHE[identity] = (str(entry.user_id), entry.path)

        result: dict[str, set[RobloxProcessIdentity]] = {}
        for identity, (uid, _) in _PID_UID_CACHE.items():
            if uid in wanted_user_ids:
                result.setdefault(uid, set()).add(identity)

    return result


def _get_configured_user_ids(manager) -> set[str]:
    wanted = set()
    for username in load_configs().keys():
        acc = manager.accounts.get(username)
        if isinstance(acc, dict):
            uid = str(acc.get("user_id", "") or "")
            if uid and uid != "0":
                wanted.add(uid)
    return wanted


def find_running_processes_for_user(
    manager,
    user_id: str,
) -> set[RobloxProcessIdentity]:
    normalized_user_id = str(user_id)
    wanted = _get_configured_user_ids(manager) | {normalized_user_id}
    return scan_pid_uid_map(wanted).get(normalized_user_id, set())


# How often a monitored client is looked at (its log, window and memory, via the tracker).
_TICK_SECONDS = 2.0
_DISCONNECT_GRACE_SECONDS = 30.0
_TELEPORT_TIMEOUT_SECONDS = 120.0
_PRESENCE_WITH_LOG_SECONDS = 60
_TROUBLE_LABELS = {
    "disconnected": "Disconnect detected",
    "crashed": "Client crashed or was closed",
    "hung": "Client not responding",
    "memory": "Restarted to free memory",
    "left": "Left the game",
}
# Troubles a relaunch can't fix; rejoining would make them worse.
_STOPS = {
    "left": "you left the game",
    "elsewhere": "account signed in elsewhere",
    "challenge": "Roblox wants a human check, open the account in a browser",
    "standing": "the account is banned or locked",
}
# Waiting for memory: launch anyway after this long, so a full PC never stalls rejoins forever.
_ROOM_WAIT_MAX_SECONDS = 600.0


def room_for_client(account: str) -> tuple[bool, str]:
    """Whether one more client fits in the PC's memory right now, and why not. The same
    measure as the launch check (memory_recycler.room_for), so both agree."""
    from features import memory_recycler

    settings = settings_store.load()
    if account in (settings.get("full_quality_accounts") or []):
        return True, ""
    if not settings.get("wait_for_room", True):
        return True, ""
    clients = client_tracker.get_tracker().clients()
    if not clients:
        return True, ""
    room = memory_recycler.room_for(1, clients)
    if room.fits:
        return True, ""
    return False, (f"memory {room.percent:.0f}% used, {room.available_mb:.0f} MB free, "
                   f"about {room.need_mb:.0f} MB needed")


def _signed_in_elsewhere(reason: str) -> bool:
    text = reason or ""
    return "273" in text or "Same account" in text or "DuplicateLogin" in text


# Crash breaker: at most N relaunches of one account per window, with growing waits.
_BREAKER_LOCK = threading.Lock()
_RELAUNCHES: dict[str, list[float]] = {}


def _breaker_recent(account: str, window_seconds: float) -> list[float]:
    now = time.time()
    with _BREAKER_LOCK:
        recent = [at for at in _RELAUNCHES.get(account, []) if now - at < window_seconds]
        _RELAUNCHES[account] = recent
        return recent


def _breaker_count(account: str) -> int:
    with _BREAKER_LOCK:
        return len(_RELAUNCHES.get(account, []))


def _breaker_backoff(account: str, settings: dict) -> float | None:
    """Seconds to wait before the next relaunch, or None when the breaker has tripped."""
    limit = int(settings.get("recovery_breaker_max", 3) or 0)
    if limit <= 0:
        return 0.0
    window = max(1, int(settings.get("recovery_breaker_window_min", 10) or 10)) * 60
    recent = _breaker_recent(account, window)
    if len(recent) >= limit:
        return None
    return 0.0 if not recent else float(min(300, 10 * 2 ** (len(recent) - 1)))


def _breaker_note(account: str) -> None:
    with _BREAKER_LOCK:
        _RELAUNCHES.setdefault(account, []).append(time.time())


_presence_lock = threading.Lock()
_presence_next_time = 0.0

def _wait_presence_slot(stop_event: threading.Event, gap: float = 0.4) -> bool:
    global _presence_next_time
    while True:
        now = time.time()
        with _presence_lock:
            wait = _presence_next_time - now
            if wait <= 0:
                _presence_next_time = now + gap
                return True
        sleep = min(0.25, max(0.05, wait))
        if stop_event.wait(sleep):
            return False

class AutoRejoinWorker:
    def __init__(
        self,
        account:   str,
        config:    dict,
        manager,
        on_status: Callable[[str, str], None],  # (account, status_string)
    ):
        self.account = account
        self.config = config
        self.manager = manager
        self.on_status = on_status

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._process_identity: RobloxProcessIdentity | None = None
        self._owned_processes: set[RobloxProcessIdentity] = set()
        self._next_presence = 0.0
        self._presence_fails = 0
        self._last_reason = ""
        self._outage_tries = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"AutoRejoin-{self.account}",
        )
        self._thread.start()

    def stop(self, join_timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=join_timeout)

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _emit(self, status: str) -> None:
        try:
            self.on_status(self.account, status)
        except Exception:
            pass

    def _wait(self, seconds: float) -> bool:
        base = max(3, int(seconds))
        jitter = random.uniform(0.2, min(1.5, base * 0.2))
        return self._stop.wait(base + jitter)

    def _current_cookie(self, fallback: str) -> str:
        # Re-read so a cookie re-imported while monitoring is picked up.
        data = self.manager.accounts.get(self.account)
        return (data.get("cookie") if isinstance(data, dict) else "") or fallback

    def _can_launch(self) -> bool:
        if not self.config.get("check_internet", True):
            return True
        return _has_internet()

    def _wait_for_room(self) -> bool:
        """Waits while one more client wouldn't fit in memory, at most 10 minutes. False
        when Auto-Rejoin was stopped meanwhile."""
        deadline = time.monotonic() + _ROOM_WAIT_MAX_SECONDS
        said = False
        while not self._stop.is_set():
            fits, why = room_for_client(self.account)
            if fits:
                return True
            if time.monotonic() >= deadline:
                print(f"[Auto-Rejoin] [{self.account}] Still no room after 10 min ({why}); launching anyway")
                return True
            if not said:
                said = True
                print(f"[Auto-Rejoin] [{self.account}] Waiting for room: {why}")
                activity_log.record("waiting", self.account, why)
            self._emit(f"Waiting for room ({why})")
            if self._stop.wait(15):
                return False
        return False

    def _launch_and_track(
        self,
        user_id: str,
        place_id: str,
        private_server: str,
        job_id: str,
    ) -> bool:
        with _LAUNCH_LOCK:
            processes_before = _get_roblox_processes(force=True)
            identities_before = {
                (pid, process_data[0])
                for pid, process_data in processes_before.items()
            }

            settings = settings_store.load()
            ok = self.manager.launch_roblox(
                self.account, place_id, private_server,
                launcher_preference=settings.get("roblox_launcher", "default"),
                job_id=job_id,
                custom_launcher_path=settings.get("custom_roblox_launcher_path", ""),
                # Auto-Rejoin closes or adopts the account's clients itself.
                duplicate_guard=False,
            )
            if not ok:
                return False

            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                if self._stop.wait(0.5):
                    return False

                processes_after = _get_roblox_processes(force=True)
                candidates: set[RobloxProcessIdentity] = set()
                for pid, process_data in processes_after.items():
                    identity = (pid, process_data[0])
                    if identity in identities_before:
                        continue
                    resolved_user_id = presence_mod._get_user_id_from_pid(
                        pid,
                        set(),
                    )
                    if str(resolved_user_id or "") == str(user_id):
                        candidates.add(identity)

                if candidates:
                    self._owned_processes = candidates
                    self._process_identity = max(
                        candidates,
                        key=lambda item: item[1],
                    )
                    print(
                        f"[Auto-Rejoin] [{self.account}] Tracked PID "
                        f"{self._process_identity[0]} for user {user_id}."
                    )
                    if len(candidates) > 1:
                        print(
                            f"[Auto-Rejoin] [{self.account}] Detected "
                            f"{len(candidates)} matching Roblox processes."
                        )
                    return True

            processes_after = _get_roblox_processes(force=True)
            identities_after = {
                (pid, process_data[0])
                for pid, process_data in processes_after.items()
            }
            matching_identities: set[RobloxProcessIdentity] = set()
            for identity in identities_after - identities_before:
                resolved_user_id = presence_mod._get_user_id_from_pid(
                    identity[0],
                    set(),
                )
                if str(resolved_user_id or "") == str(user_id):
                    matching_identities.add(identity)

            for identity in matching_identities:
                closed, detail = _terminate_process(
                    identity,
                    self.account,
                    self._stop,
                )
                if not closed:
                    print(
                        f"[Auto-Rejoin] [{self.account}] Could not clean "
                        f"unresolved PID {identity[0]}: {detail}"
                    )

            print(
                f"[Auto-Rejoin] [{self.account}] Could not resolve the "
                "new Roblox process to the account."
            )
            return False

    def _other_launch_client(self, tracker, user_id: str) -> set[RobloxProcessIdentity]:
        """The account's running clients. When someone else just launched it (a Join from
        the app, while this one was closing the old client), waits for that client to
        start, so it is adopted rather than signed out by a second launch."""
        deadline = time.monotonic() + client_tracker.PENDING_SECONDS + 5
        while True:
            found = find_running_processes_for_user(self.manager, user_id)
            if found or self._stop.is_set() or time.monotonic() >= deadline:
                return found
            try:
                starting = tracker.running_for(self.account)[1]
            except Exception:
                starting = False
            if not starting:
                return found
            self._emit("Waiting for a client launched elsewhere to start")
            if self._stop.wait(2.0):
                return found

    def _is_in_game(
        self,
        user_id,
        cookie: str,
        place_id: str,
        check_place_id: bool = True,
    ) -> tuple[str, str]:
        if not self._process_identity or not _identity_matches(self._process_identity):
            return "disconnected", ""
        if not _wait_presence_slot(self._stop):
            return "unavailable", ""
        try:
            presence = RobloxAPI.get_player_presence(user_id, cookie)
            if not presence:
                return "unavailable", ""
            in_game = presence.get("in_game", False)
            cur_pid = presence.get("place_id")
            game_id = presence.get("game_id", "")
            status = presence.get("status")
            online = bool(status) if status is not None else bool(in_game)
            if not online:
                return "disconnected", game_id
            if not check_place_id:
                return "in_game", game_id
            if in_game:
                try:
                    if int(cur_pid) == int(place_id):
                        return "in_game", game_id
                except (TypeError, ValueError):
                    pass
            return "disconnected", game_id
        except Exception as e:
            print(f"[Auto-Rejoin] [{self.account}] Presence error: {e}")
            return "unavailable", ""

    def _check_client(
        self,
        tracker,
        user_id,
        cookie: str,
        place_id: str,
        check_presence: bool,
        check_place_id: bool,
        check_interval: int,
    ) -> tuple[str | None, str]:
        """What, if anything, is wrong with the account's client: None, or one of
        _TROUBLE_LABELS / _STOPS, plus the server to go back to ('' for a fresh one)."""
        identity = self._process_identity
        client = tracker.get(identity) if identity else None
        facts = client.facts if client else None
        if identity:
            # Kept while relaunches fail (no client then), so every retry follows the first drop.
            self._last_reason = facts.reason if facts else ""

        if not identity or not _identity_matches(identity):
            # Gone. The memory recycler may have closed it to free memory: same server.
            if client is not None and client.recycle:
                return "memory", self._log_server(facts, place_id)
            # Otherwise its log says whether the player left or Roblox dropped it.
            if facts and facts.disconnected and facts.left and not facts.teleporting:
                return "left", ""
            if facts and facts.disconnected:
                return "disconnected", self._log_server(facts, place_id)
            return "crashed", self._log_server(facts, place_id)

        if client is not None and client.tail is not None:
            tail = client.tail
            if facts.challenged:
                return "challenge", ""
            # A teleport can disconnect and join again within seconds, logged or not:
            # a disconnect only counts once no new join followed for a while.
            if (
                facts.disconnected
                and not facts.teleporting
                and tail.disconnected_for() >= _DISCONNECT_GRACE_SECONDS
            ):
                if facts.left and _signed_in_elsewhere(facts.reason):
                    return "elsewhere", ""
                return "disconnected", self._log_server(facts, place_id)
            if facts.teleporting and tail.teleporting_for() >= _TELEPORT_TIMEOUT_SECONDS:
                return "disconnected", ""

        if client is not None:
            if client.hung and settings_store.get("recovery_restart_on_hang", False):
                return "hung", ""
            if tracker.memory_high(client):
                return "memory", self._log_server(facts, place_id)

        # The presence API is the fallback: always when the client's log isn't found, and for
        # the place check at most once a minute (Roblox limits cookie APIs per account).
        if check_presence and time.monotonic() >= self._next_presence:
            has_log = bool(client and client.tail)
            if not has_log or check_place_id:
                self._next_presence = time.monotonic() + (
                    max(_PRESENCE_WITH_LOG_SECONDS, check_interval) if has_log else check_interval
                )
                state, game_id = self._is_in_game(
                    user_id,
                    self._current_cookie(cookie),
                    place_id,
                    check_place_id,
                )
                if state == "in_game":
                    self._presence_fails = 0
                elif state == "disconnected":
                    self._presence_fails += 1
                    if self._presence_fails >= 2:
                        self._presence_fails = 0
                        return "disconnected", game_id or ""
        return None, ""

    @staticmethod
    def _log_server(facts, place_id: str) -> str:
        # Back into the same server only when it was the configured place, not a sub-place
        # a teleport went to.
        if facts and facts.job_id and str(facts.place_id) == str(place_id):
            return facts.job_id
        return ""

    def _run(self) -> None:
        cfg = self.config
        place_id = str(cfg.get("place_id", ""))
        private_server = cfg.get("private_server", "")
        job_id = cfg.get("job_id", "")
        check_interval = int(cfg.get("check_interval", 10))
        max_retries = int(cfg.get("max_retries", 5))
        check_presence = bool(cfg.get("check_presence", True))
        check_place_id = bool(cfg.get("check_place_id", True))

        if not place_id:
            self._emit("ERROR: no place_id")
            return
        if self.account not in self.manager.accounts:
            self._emit("ERROR: account not found")
            return

        acc_data = self.manager.accounts[self.account]
        cookie = acc_data.get("cookie", "")
        user_id = acc_data.get("user_id")
        if not user_id:
            user_id = RobloxAPI.get_user_id_from_username(self.account)
            if user_id:
                acc_data["user_id"] = user_id
                try:
                    self.manager.save_accounts()
                except Exception:
                    pass

        if not user_id:
            self._emit("ERROR: cannot resolve user ID")
            return
        if account_standing.blocks_relaunch(acc_data):
            standing = account_standing.LABELS.get(account_standing.get(acc_data), "blocked")
            self._emit(f"STOPPED: account is {standing.lower()}")
            print(f"[Auto-Rejoin] [{self.account}] Not started: the account is {standing.lower()}")
            return

        stagger = random.uniform(4.0, 8.0)
        if self._stop.wait(stagger):
            return

        retry_count = 0

        if not self._process_identity or not _identity_matches(self._process_identity):
            while not self._stop.is_set():
                existing_processes = find_running_processes_for_user(
                    self.manager,
                    str(user_id),
                )
                if existing_processes:
                    self._owned_processes = existing_processes
                    self._process_identity = max(
                        existing_processes,
                        key=lambda item: item[1],
                    )
                    print(
                        f"[Auto-Rejoin] [{self.account}] Adopted existing PID "
                        f"{self._process_identity[0]} for user {user_id}"
                    )
                    self._emit(f"ACTIVE - Place {place_id} (existing client)")
                    break

                self._emit(f"Launching... (Place {place_id})")
                while not self._stop.is_set() and not self._can_launch():
                    if self._wait(check_interval):
                        return
                if self._stop.is_set():
                    return
                if not self._wait_for_room():
                    return

                ok = self._launch_and_track(
                    str(user_id),
                    place_id,
                    private_server,
                    job_id,
                )
                if ok:
                    self._emit(f"ACTIVE - Place {place_id}")
                    break

                retry_count += 1
                in_outage = outage.active() and not outage.expired()
                self._emit(f"Launch failed ({retry_count}/{max_retries})")
                if retry_count >= max_retries and not in_outage:
                    self._emit("STOPPED: max retries")
                    activity_log.record("gave_up", self.account, "launch failed too often")
                    return
                if self._wait(outage.wait_for(retry_count - 1) if in_outage else check_interval):
                    return

        self._emit(f"ACTIVE - Place {place_id}")
        tracker = client_tracker.get_tracker(self.manager)
        self._next_presence = time.monotonic() + check_interval

        while not self._stop.is_set():
            try:
                trouble, game_id = self._check_client(
                    tracker,
                    user_id,
                    cookie,
                    place_id,
                    check_presence,
                    check_place_id,
                    check_interval,
                )
                if trouble is None:
                    retry_count = 0
                    if self._stop.wait(_TICK_SECONDS):
                        break
                    continue

                settings = settings_store.load()
                reason = self._last_reason
                fresh_drop = self._process_identity is not None
                policy = disconnect_reasons.policy(reason) if trouble == "disconnected" else disconnect_reasons.REJOIN
                if policy == disconnect_reasons.NEVER:
                    code = disconnect_reasons.code_of(reason)
                    trouble = "left" if code == 285 else ("elsewhere" if code in (264, 273) else "never")
                if trouble == "left" and settings.get("recovery_rejoin_after_leave", False):
                    trouble = "disconnected"
                    policy = disconnect_reasons.REJOIN
                if trouble == "challenge":
                    if account_standing.set_standing(self.manager, self.account, account_standing.LOCKED):
                        try:
                            self.manager.save_accounts()
                        except Exception:
                            pass
                if trouble not in ("left", "elsewhere", "never", "challenge") and account_standing.blocks_relaunch(
                    self.manager.accounts.get(self.account)
                ):
                    trouble = "standing"
                if fresh_drop and trouble in _TROUBLE_LABELS:
                    plain = disconnect_reasons.plain(reason)
                    activity_log.record_once(
                        "dropped", self.account,
                        f"{_TROUBLE_LABELS[trouble]}: {plain}" if plain else _TROUBLE_LABELS[trouble],
                    )
                    if trouble == "disconnected" and disconnect_reasons.is_outage(reason):
                        outage.note_drop(self.account)
                if trouble in _STOPS or trouble == "never":
                    message = _STOPS.get(trouble) or f"not rejoined: {disconnect_reasons.plain(reason)}"
                    print(f"[Auto-Rejoin] [{self.account}] Stopped: {message}")
                    advice = disconnect_reasons.advice(reason)
                    if advice:
                        print(f"[Auto-Rejoin] [{self.account}] {advice[1]}")
                    self._emit(f"STOPPED: {message}")
                    activity_log.record("gave_up", self.account, message)
                    if trouble not in ("left", "challenge"):
                        discord_alerts.notify("gave_up", self.account, message[:1].upper() + message[1:] + ".")
                    break

                in_outage = outage.active() and not outage.expired()
                backoff = 0.0 if in_outage else _breaker_backoff(self.account, settings)
                if backoff is None:
                    message = (
                        f"crash breaker, {_breaker_count(self.account)} relaunches in "
                        f"{int(settings.get('recovery_breaker_window_min', 10))} min"
                    )
                    print(f"[Auto-Rejoin] [{self.account}] Stopped: {message}")
                    self._emit(f"STOPPED: {message}")
                    discord_alerts.notify("breaker", self.account, f"Stopped after a {message}.")
                    activity_log.record("gave_up", self.account, message)
                    break
                wait_note = "relaunched recently"
                if in_outage:
                    backoff = outage.wait_for(self._outage_tries)
                    self._outage_tries += 1
                    wait_note = "Roblox or the connection is down"
                elif policy == disconnect_reasons.BACK_OFF and backoff < disconnect_reasons.BACK_OFF_SECONDS:
                    backoff = disconnect_reasons.BACK_OFF_SECONDS
                    wait_note = disconnect_reasons.plain(reason) or "Roblox needs a moment"

                retry_count += 1
                print(
                    f"[Auto-Rejoin] [{self.account}] {_TROUBLE_LABELS[trouble]}, "
                    f"attempt {retry_count}/{max_retries}"
                )
                self._emit(f"Rejoining... ({retry_count}/{max_retries})")

                identities_to_close = set(self._owned_processes)
                if self._process_identity:
                    identities_to_close.add(self._process_identity)
                identities_to_close.update(
                    find_running_processes_for_user(
                        self.manager,
                        str(user_id),
                    )
                )

                cleanup_ok = True
                for identity in sorted(
                    identities_to_close,
                    key=lambda item: item[1],
                ):
                    tracker.mark_closing(identity)
                    closed, detail = _terminate_process(
                        identity,
                        self.account,
                        self._stop,
                    )
                    if not closed:
                        cleanup_ok = False
                        print(
                            f"[Auto-Rejoin] [{self.account}] Cleanup "
                            f"failed for PID {identity[0]}: {detail}"
                        )

                if not cleanup_ok:
                    self._emit("Rejoin delayed: closing old client")
                    if self._wait(check_interval):
                        break
                    continue

                self._process_identity = None
                self._owned_processes.clear()

                if backoff > 0:
                    self._emit(f"Rejoining in {int(backoff)}s ({wait_note})")
                    if self._stop.wait(backoff):
                        break

                while not self._stop.is_set() and not self._can_launch():
                    if self._wait(check_interval):
                        break

                if self._stop.is_set():
                    break

                if policy == disconnect_reasons.TO_PLACE:
                    # The server is gone or refused the account: any other server of the game.
                    rejoin_jid = ""
                elif not disconnect_reasons.same_server_ok(reason):
                    rejoin_jid = job_id
                else:
                    rejoin_jid = job_id if job_id else game_id
                existing_processes = self._other_launch_client(tracker, str(user_id))
                if existing_processes:
                    self._owned_processes = existing_processes
                    self._process_identity = max(
                        existing_processes,
                        key=lambda item: item[1],
                    )
                    ok = True
                    print(
                        f"[Auto-Rejoin] [{self.account}] Adopted existing "
                        f"PID {self._process_identity[0]} instead of relaunching"
                    )
                else:
                    if not self._wait_for_room():
                        break
                    # A restart to free memory is ours, not a failing account.
                    if not in_outage and trouble != "memory":
                        _breaker_note(self.account)
                    ok = self._launch_and_track(
                        str(user_id),
                        place_id,
                        private_server,
                        rejoin_jid,
                    )

                if ok:
                    print(f"[Auto-Rejoin] [{self.account}] Rejoin successful")
                    plain = disconnect_reasons.plain(reason)
                    activity_log.record(
                        "rejoined", self.account,
                        f"after {_TROUBLE_LABELS[trouble].lower()}" + (f" ({plain})" if plain else ""),
                    )
                    discord_alerts.notify(
                        "restarted", self.account,
                        f"{_TROUBLE_LABELS[trouble]}"
                        + (f" ({plain})" if plain else "")
                        + f"; launched again into place {place_id}.",
                    )
                    retry_count = 0
                    self._presence_fails = 0
                    self._last_reason = ""
                    self._outage_tries = 0
                    self._emit(f"ACTIVE - Place {place_id}")
                    if self._stop.wait(10):
                        break
                else:
                    self._emit(f"Launch failed ({retry_count}/{max_retries})")
                    if retry_count >= max_retries and not in_outage:
                        self._emit("STOPPED: max retries reached")
                        print(f"[Auto-Rejoin] [{self.account}] Max retries reached, stopping.")
                        activity_log.record("gave_up", self.account, "launch failed too often")
                        break
                    if self._wait(check_interval):
                        break

            except Exception as e:
                print(f"[Auto-Rejoin] [{self.account}] Unhandled error: {e}")
                self._emit(f"ERROR: {e}")
                if self._wait(check_interval):
                    break

        self._emit("INACTIVE")
        print(f"[Auto-Rejoin] [{self.account}] Worker stopped.")
