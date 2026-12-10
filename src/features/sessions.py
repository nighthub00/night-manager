"""
features/sessions.py
An account's Roblox sign-ins, looked after from here:

- Sign out other sessions: ends every other sign-in of the account (browsers, other tools,
  exported or shared cookies). Roblox hands back a new .ROBLOSECURITY, which the cookie-rotation
  hook saves for the account before anything else uses the old one.
- Refresh sessions (off by default): the same, every 3 days per account, so a cookie never runs
  out. Accounts with a client running are skipped, so a game is never cut off.
- Security checkup: 2-step verification, a verified email, a verified phone and an account PIN,
  each OK, Missing or Unknown. Nothing is stored; the email address is never read out.

Endpoints follow RoALT (MIT, github.com/inspectsoftware/RoALT, roblox_api/endpoints.rs).
"""

from __future__ import annotations

import time
from http.cookiejar import DefaultCookiePolicy

import requests

from classes.operation_result import OperationResult
from classes.roblox_api import RobloxAPI, install_cookie_rotation_hook

LOGOUT_OTHERS_URL = "https://auth.roblox.com/v2/logoutfromallsessionsandreauthenticate"
AUTHENTICATED_URL = "https://users.roblox.com/v1/users/authenticated"
TWO_STEP_URL = "https://twostepverification.roblox.com/v1/users/{}/configuration"
EMAIL_URL = "https://accountsettings.roblox.com/v1/email"
PHONE_URL = "https://accountinformation.roblox.com/v1/phone"
PIN_URL = "https://auth.roblox.com/v1/account/pin"

REFRESH_EVERY_SECONDS = 3 * 86400
OK, MISSING, UNKNOWN = "ok", "missing", "unknown"
_MEDIA_TYPES = ("Email", "SMS", "Authenticator", "RecoveryCode", "SecurityKey", "CrossDevice",
                "Password", "Passkey")


def _session() -> requests.Session:
    session = requests.Session()
    # No jar: Set-Cookie must never ride along to another request. The rotation hook saves
    # the account's new cookie instead.
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    install_cookie_rotation_hook(session)
    return session


def _headers(cookie: str, token: str | None = None) -> dict:
    headers = {
        "Cookie": f".ROBLOSECURITY={cookie}",
        "Referer": "https://www.roblox.com/",
        "Origin": "https://www.roblox.com",
        "Content-Type": "application/json",
    }
    if token:
        headers["X-CSRF-TOKEN"] = token
    return headers


def sign_out_other_sessions(manager, username: str) -> OperationResult:
    """Ends every other sign-in of the account and keeps the new cookie Roblox returns."""
    data = manager.accounts.get(username)
    cookie = str((data or {}).get("cookie") or "") if isinstance(data, dict) else ""
    if not cookie:
        return OperationResult.failure("SESSIONS_NO_COOKIE", "No Sign-In", f"{username} has no saved sign-in.")
    session = _session()
    try:
        token = RobloxAPI.get_csrf_token(cookie, refresh=True)
        response = session.post(LOGOUT_OTHERS_URL, headers=_headers(cookie, token), json={}, timeout=15)
        if response.status_code == 403 and response.headers.get("x-csrf-token"):
            response = session.post(
                LOGOUT_OTHERS_URL, headers=_headers(cookie, response.headers["x-csrf-token"]), json={}, timeout=15,
            )
    except requests.RequestException as exc:
        return OperationResult.failure(
            "SESSIONS_NETWORK", "Roblox Not Reached", "Roblox couldn't be reached; nothing changed.",
            detail=f"{type(exc).__name__}", retryable=True,
        )
    finally:
        session.close()
    if response.status_code == 401:
        return OperationResult.failure("SESSIONS_SIGNED_OUT", "Sign-In Expired",
                                       f"{username}'s saved sign-in no longer works. Sign in again.")
    if response.status_code != 200:
        return OperationResult.failure(
            "SESSIONS_REFUSED", "Roblox Refused",
            f"Roblox answered HTTP {response.status_code}; the other sessions may still be signed in.",
            retryable=response.status_code in (429, 500, 502, 503),
        )
    new_cookie = str((manager.accounts.get(username) or {}).get("cookie") or "")
    if not new_cookie or new_cookie == cookie:
        return OperationResult.failure(
            "SESSIONS_NO_NEW_COOKIE", "Sign In Again",
            f"Roblox signed out {username}'s sessions but didn't hand back a new sign-in. "
            "Sign in to this account again.",
        )
    with manager._accounts_lock:
        manager.accounts[username]["session_refreshed_at"] = time.time()
        manager.save_accounts()
    # A last look that the new cookie works (it was already saved either way: the old one is gone).
    try:
        check = requests.get(AUTHENTICATED_URL, headers={"Cookie": f".ROBLOSECURITY={new_cookie}"}, timeout=8)
        works = check.status_code == 200
    except requests.RequestException:
        works = None
    if works is False:
        return OperationResult.failure(
            "SESSIONS_NEW_COOKIE_BAD", "Sign In Again",
            f"Roblox signed out {username}'s sessions, but the new sign-in didn't work. Sign in again.",
        )
    return OperationResult.success(f"Signed out every other session of {username}.")


def due_for_refresh(manager, running: set[str], now: float | None = None) -> list[str]:
    """Signed-in accounts without a running client whose session is over 3 days old,
    oldest first."""
    now = time.time() if now is None else now
    due = []
    for username, data in list(manager.accounts.items()):
        if not isinstance(data, dict) or not data.get("cookie") or username in running:
            continue
        if data.get("cookie_valid") is False or data.get("standing") in ("banned", "locked"):
            continue
        last = float(data.get("session_refreshed_at") or data.get("added_at") or 0)
        if not last:
            # Never refreshed here: start counting now instead of refreshing every account at once.
            with manager._accounts_lock:
                data["session_refreshed_at"] = now
            continue
        if now - last >= REFRESH_EVERY_SECONDS:
            due.append((last, username))
    return [name for _, name in sorted(due)]


def _enabled_methods(config: dict) -> list[str]:
    names = []
    for method in config.get("methods") or []:
        if not isinstance(method, dict) or not method.get("enabled"):
            continue
        media = method.get("mediaType")
        if isinstance(media, int) and 0 <= media < len(_MEDIA_TYPES):
            name = _MEDIA_TYPES[media]
        else:
            name = next((m for m in _MEDIA_TYPES if str(media).lower() == m.lower()), "")
        if name and name not in ("RecoveryCode", "Password"):
            names.append(name)
    return names


def security_checkup(cookie: str, user_id: str) -> dict:
    """{"two_step": (state, detail), "email": ..., "phone": ..., "pin": ...}."""
    http = requests.Session()
    http.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    install_cookie_rotation_hook(http)
    headers = {"Cookie": f".ROBLOSECURITY={cookie}"}

    def _get(url):
        try:
            response = http.get(url, headers=headers, timeout=8)
            return response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError):
            return None

    result = {}
    two_step = _get(TWO_STEP_URL.format(user_id))
    if isinstance(two_step, dict):
        methods = _enabled_methods(two_step)
        result["two_step"] = (OK, ", ".join(methods)) if methods else (MISSING, "")
    else:
        result["two_step"] = (UNKNOWN, "")
    email = _get(EMAIL_URL)
    if isinstance(email, dict):
        result["email"] = (OK, "") if email.get("verified") else (MISSING, "not verified" if email.get("emailAddress") else "none")
    else:
        result["email"] = (UNKNOWN, "")
    phone = _get(PHONE_URL)
    if isinstance(phone, dict):
        result["phone"] = (OK, "") if phone.get("phone") and phone.get("isVerified") else (MISSING, "")
    else:
        result["phone"] = (UNKNOWN, "")
    pin = _get(PIN_URL)
    if isinstance(pin, dict) and "isEnabled" in pin:
        result["pin"] = (OK, "") if pin.get("isEnabled") else (MISSING, "")
    else:
        result["pin"] = (UNKNOWN, "")
    http.close()
    return result
