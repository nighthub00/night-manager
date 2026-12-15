"""
features/memory_recycler.py
Memory recycler: Roblox clients keep more memory the longer they run. After a few hours the
PC runs out, and the next client you open crashes while it loads. The recycler restarts a
client before that happens: when the PC's memory stays above a set percent, the background
client holding the most memory is closed and launched again into the same server (or the
same private server), so its memory starts over. A client over a per-client limit is
restarted the same way.

It never restarts the client you play, a main account, an account marked "never restart",
a client that isn't in a game, or one younger than MIN_AGE; at most one every COOLDOWN.
Accounts on Auto-Rejoin are handed to their own worker (it closes and rejoins them); the
rest are relaunched here.

Also here: the launch check (`room_for`: is there memory for N more clients, and which
client could make room) and the memory reading a "crashed while loading" notice quotes.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import psutil

from features import activity_log, settings_store

ABOVE_SECONDS = 30       # memory must stay over the line this long before a restart
COOLDOWN = 180           # at most one restart every 3 minutes
MIN_AGE = 15 * 60        # a client younger than this has nothing to give back
MIN_GAIN_MB = 768        # a restart must free at least this much over a fresh client
REPEAT_AFTER = 3600      # the same account is restarted at most once an hour
FRESH_CLIENT_MB = 1500   # what a new client needs, until running ones tell us better
RESERVE_MB = 1024        # kept free for Windows and everything else
RELAUNCH_WAIT_MAX = 600  # a restarted client waits at most this long for room

DEFAULT_PERCENT = 85
LAUNCH_ASK = "ask"
LAUNCH_ALWAYS = "always"
LAUNCH_OFF = "off"

_LOCK = threading.Lock()
_samples: deque[tuple[float, float]] = deque(maxlen=60)   # (time, percent used), 2 s apart
_above_since = 0.0
_last_restart = 0.0
_busy: dict[str, str] = {}        # account -> what is happening to it right now
_history: list[tuple[float, str, float]] = []   # (at, account, MB it held)
_quiet_note_at = 0.0

# Set by the UI: the account manager, whether Auto-Rejoin owns an account, and a callback
# for a short note to show the user: notify(account, text, kind), "{name}" in the text
# standing for the account as the UI shows it (Streamer Mode hides names).
_manager = None
_rejoin_owner: Callable[[str], bool] = lambda _account: False
_notify: Callable[[str, str, str], None] = lambda _account, _text, _kind: None


def attach(manager, rejoin_owner: Callable[[str], bool] | None = None,
           notify: Callable[[str, str, str], None] | None = None) -> None:
    global _manager, _rejoin_owner, _notify
    _manager = manager
    if rejoin_owner is not None:
        _rejoin_owner = rejoin_owner
    if notify is not None:
        _notify = notify


# settings

def enabled(settings: dict | None = None) -> bool:
    settings = settings if settings is not None else settings_store.load()
    return bool(settings.get("memory_recycler_enabled", True))


def limit_percent(settings: dict | None = None) -> int:
    settings = settings if settings is not None else settings_store.load()
    value = settings.get("memory_recycler_percent", DEFAULT_PERCENT)
    try:
        return max(50, min(98, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_PERCENT


def client_limit_mb(settings: dict | None = None) -> int:
    settings = settings if settings is not None else settings_store.load()
    try:
        return max(0, int(settings.get("recovery_memory_limit_mb", 0) or 0))
    except (TypeError, ValueError):
        return 0


def launch_mode(settings: dict | None = None) -> str:
    settings = settings if settings is not None else settings_store.load()
    mode = str(settings.get("memory_launch_check", LAUNCH_ASK) or LAUNCH_ASK)
    return mode if mode in (LAUNCH_ASK, LAUNCH_ALWAYS, LAUNCH_OFF) else LAUNCH_ASK


def exempt_accounts(settings: dict | None = None) -> set[str]:
    """Accounts never restarted: main accounts and the ones marked "never restart"."""
    settings = settings if settings is not None else settings_store.load()
    names = set(settings.get("full_quality_accounts") or [])
    names.update(settings.get("memory_recycler_never") or [])
    return {str(name) for name in names if name}


# memory readings

def _memory() -> tuple[float, float, float]:
    """(percent used, MB available, MB total)."""
    try:
        memory = psutil.virtual_memory()
        return float(memory.percent), memory.available / 1048576, memory.total / 1048576
    except (psutil.Error, OSError):
        return 0.0, 0.0, 0.0


def _memory_percent() -> float:
    return _memory()[0]


def sample(now: float | None = None) -> float:
    """Takes one reading (the tracker does every 2 s) and returns it."""
    used = _memory_percent()
    with _LOCK:
        _samples.append((now if now is not None else time.time(), used))
    return used


def peak_percent(seconds: float = 30.0, now: float | None = None) -> float:
    """The highest reading in the last `seconds`: what a client that just died went through."""
    now = now if now is not None else time.time()
    with _LOCK:
        recent = [used for at, used in _samples if now - at <= seconds]
    return max(recent) if recent else _memory_percent()


# picking a client

def restartable(clients: list, played_pid: int, exempt: set[str], now: float | None = None) -> list:
    """Clients that may be restarted, the one holding the most memory first. A client that
    would come back about as big, or was restarted within the hour, is left alone: memory
    full for some other reason must not restart clients round and round."""
    now = now if now is not None else time.time()
    with _LOCK:
        busy = set(_busy)
        recent = {account for at, account, _mb in _history if now - at < REPEAT_AFTER}
    fresh = fresh_client_mb(clients, now)
    found = [
        client for client in clients
        if client.pid != played_pid
        and client.username
        and client.username not in exempt
        and client.username not in busy
        and client.username not in recent
        and client.private_mb - fresh >= MIN_GAIN_MB
        and client.state == "in game"
        and not client.closing
        and not client.hung
        and now - client.create_time >= MIN_AGE
    ]
    return sorted(found, key=lambda client: client.private_mb, reverse=True)


def pick(clients: list, played_pid: int, exempt: set[str], now: float | None = None):
    candidates = restartable(clients, played_pid, exempt, now)
    return candidates[0] if candidates else None


def fresh_client_mb(clients: list, now: float | None = None) -> float:
    """What one more client will need: running clients in their first half hour say it best."""
    now = now if now is not None else time.time()
    young = [c.private_mb for c in clients
             if c.private_mb > 0 and c.state == "in game" and now - c.create_time < 1800]
    if not young:
        return float(FRESH_CLIENT_MB)
    return max(900.0, min(3000.0, statistics.median(young) * 1.1))


# the background tick

def tick(clients: list, played_pid: int, exempt: set[str], restart: Callable | None = None,
         now: float | None = None, settings: dict | None = None) -> str:
    """Client-tracker step (every 2 s). Restarts one client when memory has been too high
    for too long, or one client has gone over its own limit. Returns the account, or ""."""
    global _above_since, _last_restart, _quiet_note_at
    now = now if now is not None else time.time()
    used = sample(now)
    settings = settings if settings is not None else settings_store.load()
    if not enabled(settings) or not clients:
        _above_since = 0.0
        return ""
    restart = restart or restart_client
    limit = limit_percent(settings)

    # A single client over its own limit: no need to wait for the whole PC.
    per_client = client_limit_mb(settings)
    over = None
    if per_client:
        for client in restartable(clients, played_pid, exempt, now):
            client.memory_high_ticks = client.memory_high_ticks + 1 if client.private_mb >= per_client else 0
            if client.private_mb >= per_client and client.memory_high_ticks * 2 >= ABOVE_SECONDS:
                over = client
                break

    if used < limit:
        _above_since = 0.0
    elif not _above_since:
        _above_since = now

    if now - _last_restart < COOLDOWN:
        return ""
    if over is not None:
        why = f"{over.private_mb:.0f} MB, over the {per_client} MB limit"
        client = over
    elif _above_since and now - _above_since >= ABOVE_SECONDS:
        client = pick(clients, played_pid, exempt, now)
        if client is None:
            if now - _quiet_note_at > 1800:
                _quiet_note_at = now
                print(f"[WARNING] Memory recycler: memory {used:.0f}% used, but no client can be "
                      "restarted (the one you play, main accounts and new clients are left alone)")
            return ""
        why = f"PC memory {used:.0f}% used"
    else:
        return ""
    _last_restart = now
    _above_since = 0.0
    restart(client, why)
    return client.username


# restarting a client

def _target(client) -> dict:
    """Where the client goes back to: the private server it was launched into, else the
    server it is in now, else the game it was launched into."""
    from features import client_tracker

    launched = client_tracker.get_tracker().launch_target(client.username) or {}
    facts = client.facts
    place = str(facts.place_id or "")
    launched_place = str(launched.get("place_id") or "")
    private = str(launched.get("private_server") or "")
    if private:
        return {"place_id": launched_place or place, "private_server": private, "job_id": ""}
    if place and (not launched_place or launched_place == place):
        return {"place_id": place, "private_server": "", "job_id": str(facts.job_id or "")}
    if launched_place:
        # A teleport took it to another place of the game: back to the start place.
        return {"place_id": launched_place, "private_server": "", "job_id": ""}
    return {"place_id": place, "private_server": "", "job_id": ""}


def status() -> tuple[bool, str]:
    """Whether a restart is under way, and a line about it."""
    with _LOCK:
        if not _busy:
            return False, ""
        account, what = next(iter(_busy.items()))
    return True, f"Memory recycler: {account} {what}"


def recent(seconds: float = 3600.0) -> list[tuple[float, str, float]]:
    now = time.time()
    with _LOCK:
        return [row for row in _history if now - row[0] <= seconds]


def restart_client(client, why: str, wait_for_room: bool = False) -> bool:
    """Closes `client` and launches its account again (on a worker thread). False when it
    can't be done (no account name, already being restarted)."""
    account = client.username
    if not account:
        return False
    with _LOCK:
        if account in _busy:
            return False
        _busy[account] = "is restarting"
        _history.append((time.time(), account, client.private_mb))
        del _history[:-50]
    held = client.private_mb
    print(f"[INFO] Memory recycler: restarting {account}'s client ({held:.0f} MB; {why})")
    activity_log.record("recycled", account, f"restarted to free memory ({held:.0f} MB; {why})")
    if _rejoin_owner(account):
        # Auto-Rejoin owns this account: it closes the client and rejoins the same server.
        client.recycle = True
        if wait_for_room:
            # Room is needed now, not at the worker's next check.
            from features import client_tracker

            threading.Thread(target=client_tracker.get_tracker().close, args=(client.key,),
                             daemon=True, name=f"MemoryRecycler-{account}").start()
        _notify(account, f"Restarting {{name}} to free {held / 1024:.1f} GB (Auto-Rejoin brings it back)", "info")
        timer = threading.Timer(90.0, _done, args=(account,))
        timer.daemon = True
        timer.start()
        return True
    target = _target(client)
    _notify(account, f"Restarting {{name}} to free {held / 1024:.1f} GB, rejoining "
            + ("its private server" if target["private_server"] else "the same server"
               if target["job_id"] else "the game" if target["place_id"] else "Roblox"), "info")
    threading.Thread(
        target=_relaunch, args=(client, target, wait_for_room),
        daemon=True, name=f"MemoryRecycler-{account}",
    ).start()
    return True


def _done(account: str) -> None:
    with _LOCK:
        _busy.pop(account, None)


def _relaunch(client, target: dict, wait_for_room: bool) -> None:
    from features import client_tracker

    account = client.username
    try:
        tracker = client_tracker.get_tracker()
        if not tracker.close(client.key):
            print(f"[WARNING] Memory recycler: {account}'s client could not be closed")
            return
        if _manager is None:
            print(f"[WARNING] Memory recycler: {account} closed but can't be launched again here")
            return
        time.sleep(3.0)
        if wait_for_room:
            with _LOCK:
                _busy[account] = "waits for room"
            deadline = time.monotonic() + RELAUNCH_WAIT_MAX
            while time.monotonic() < deadline:
                if room_for(1).fits:
                    break
                time.sleep(10.0)
        with _LOCK:
            _busy[account] = "is launching"
        settings = settings_store.load()
        for attempt in range(2):
            result = _manager.launch_roblox(
                account, target["place_id"], target["private_server"],
                launcher_preference=settings.get("roblox_launcher", "default"),
                job_id=target["job_id"],
                custom_launcher_path=settings.get("custom_roblox_launcher_path", ""),
            )
            if result:
                print(f"[SUCCESS] Memory recycler: {account} launched again")
                return
            if attempt == 0:
                time.sleep(30.0)
        print(f"[WARNING] Memory recycler: {account} could not be launched again")
        activity_log.record("gave_up", account, "memory recycler couldn't launch it again")
        _notify(account, "{name} was restarted to free memory but couldn't be launched again", "bad")
    except Exception as exc:
        print(f"[ERROR] Memory recycler: {type(exc).__name__}: {exc}")
    finally:
        _done(account)


# the launch check

@dataclass
class Room:
    fits: bool
    percent: float
    available_mb: float
    need_mb: float                 # for all the new clients together
    candidates: list = field(default_factory=list)   # clients to restart to make room

    @property
    def freed_mb(self) -> float:
        return sum(client.private_mb for client in self.candidates)


def room_for(new_clients: int, clients: list | None = None, played_pid: int = 0,
             exempt: set[str] | None = None) -> Room:
    """Whether `new_clients` more clients fit in memory now, and if not, the fewest
    background clients whose restart would make room (biggest first, at most 3)."""
    from features import client_tracker

    percent, available, total = _memory()
    if clients is None:
        clients = client_tracker.get_tracker().clients()
    if exempt is None:
        exempt = exempt_accounts()
    if not played_pid:
        played_pid = client_tracker.foreground_pid()
    fresh = fresh_client_mb(clients)
    need = fresh * max(0, new_clients)
    if new_clients <= 0 or total <= 0 or available - need >= RESERVE_MB:
        return Room(True, percent, available, need)
    candidates = []
    freed = 0.0
    for client in restartable(clients, played_pid, exempt):
        # A restarted client comes back at about the size of a fresh one.
        candidates.append(client)
        gain = client.private_mb - fresh
        freed += gain
        if available + freed - need >= RESERVE_MB or len(candidates) >= 3:
            break
    # Even when these aren't enough for every new client, restarting them still helps.
    return Room(False, percent, available, need, candidates)
