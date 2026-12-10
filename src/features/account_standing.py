"""
features/account_standing.py
Whether Roblox has banned, warned or locked an account, kept with the account (`standing`):

- "banned": Roblox's moderation banned it (until `standing_until`, or for good);
- "warned": a warning (or a ban that has ended) waits to be accepted on roblox.com;
- "locked": Roblox wants a human check or locked it for suspicious activity;
- "" / missing: nothing known against it.

Read from usermoderation.roblox.com/v1/not-approved during sign-in checks, from a 403 with a
challenge on the sign-in check itself, and from a client's own log ("challengedByGcs").
Auto-Rejoin doesn't relaunch banned or locked accounts, and launches ask first.

The not-approved reading follows RoALT (MIT, github.com/inspectsoftware/RoALT, roblox_api).
"""

from __future__ import annotations

import time
from datetime import datetime

import requests

NOT_APPROVED_URL = "https://usermoderation.roblox.com/v1/not-approved"
CHALLENGE_HEADER = "rblx-challenge-id"
MODERATED_MESSAGE = "User is moderated"

GOOD = ""
WARNED = "warned"
BANNED = "banned"
LOCKED = "locked"

LABELS = {BANNED: "Banned", WARNED: "Warned", LOCKED: "Locked"}
NOTES = {
    BANNED: "Roblox banned this account. Auto-Rejoin leaves it alone.",
    WARNED: "Roblox has a warning for this account: accept it on roblox.com.",
    LOCKED: "Roblox wants a human check or locked this account. Sign in on roblox.com to "
            "unlock it; Auto-Rejoin leaves it alone until then.",
}


def _epoch(text) -> float | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def standing_of(data, now: float | None = None) -> tuple[str, float | None]:
    """(standing, ban end) from a not-approved answer. A ban that has ended still needs a
    click on roblox.com, so it counts as warned."""
    if not isinstance(data, dict):
        return GOOD, None
    words = ""
    for key in ("punishmentTypeDescription", "punishmentType"):
        value = data.get(key)
        if value is None:
            continue
        words = str(value).strip().lower()
        if words:
            break
    if not words:
        return GOOD, None
    now = time.time() if now is None else now
    until = _epoch(data.get("endDate"))
    if words.startswith("warn") or words.startswith("reminder") or (until is not None and until <= now):
        return WARNED, None
    return BANNED, until


def is_challenge(response) -> bool:
    """A 403 that is Roblox asking for a human check (or saying the user is moderated)."""
    if response is None or response.status_code != 403:
        return False
    if CHALLENGE_HEADER in response.headers:
        return True
    try:
        errors = response.json().get("errors") or []
        return any(str(e.get("message", "")) == MODERATED_MESSAGE for e in errors if isinstance(e, dict))
    except (ValueError, AttributeError):
        return False


def fetch(cookie: str, session: requests.Session | None = None) -> tuple[str, float | None] | None:
    """The account's standing from Roblox, or None when it couldn't be read."""
    http = session or requests
    try:
        response = http.get(
            NOT_APPROVED_URL, headers={"Cookie": f".ROBLOSECURITY={cookie}"}, timeout=8,
        )
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        return standing_of(response.json())
    except ValueError:
        return None


def get(data) -> str:
    return str(data.get("standing", "") or "") if isinstance(data, dict) else ""


def blocks_relaunch(data) -> bool:
    """Banned and locked accounts are not relaunched by Auto-Rejoin."""
    return get(data) in (BANNED, LOCKED)


def set_standing(manager, username: str, standing: str, until: float | None = None) -> bool:
    """Stores a new standing. True when it changed (and was saved by the caller or here).
    A changed standing is written to the activity log and, if it got worse, to Discord."""
    data = manager.accounts.get(username)
    if not isinstance(data, dict):
        return False
    before = get(data)
    if before == standing and data.get("standing_until") == until:
        return False
    lock = getattr(manager, "_accounts_lock", None)

    def _apply():
        if standing:
            data["standing"] = standing
            data["standing_until"] = until
        else:
            data.pop("standing", None)
            data.pop("standing_until", None)

    if lock is None:
        _apply()
    else:
        with lock:
            _apply()
    if before == standing:
        return True
    from features import activity_log, discord_alerts

    if standing:
        detail = LABELS.get(standing, standing)
        if standing == BANNED and until:
            detail += " until " + time.strftime("%d %b %H:%M", time.localtime(until))
        print(f"[WARNING] {username}: {detail}. {NOTES.get(standing, '')}")
        activity_log.record("standing", username, detail)
        discord_alerts.notify("standing", username, f"{detail}. {NOTES.get(standing, '')}")
    else:
        print(f"[INFO] {username}: no longer {LABELS.get(before, before).lower()}")
        activity_log.record("standing", username, f"no longer {LABELS.get(before, before).lower()}")
    return True
