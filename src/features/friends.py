"""
features/friends.py
Connections (Roblox's new name for friends) between the user's own saved accounts.

- Connect: makes the picked accounts connections of each other, either one main account with
  each of the others (MODE_MAIN) or every account with every other (MODE_ALL). Each pair is read
  first: already connected is skipped, a waiting request is accepted by the account it waits for,
  otherwise one account sends and the other accepts straight away.
- Auto-accept (ui setting `friends_auto_accept`, off by default): every account accepts requests
  that come from the user's other saved accounts. Requests from anyone else are never read out
  or touched: only the saved accounts' ids are asked about.

Roblox often wants a human check before it lets a request go out (a 403 with rblx-challenge-id,
or error 14). Nothing here solves or dodges that check. The pair is tried the other way round,
and when both accounts are asked, the pair is reported as needing a human check: send that
request by hand (in game, in the app or on roblox.com) and auto-accept or the next Connect
finishes it. An account that was asked once sends nothing more in that run.
"""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import requests

from classes.roblox_api import RobloxAPI, _http, _remember_csrf
from features import account_standing

FRIENDS = "https://friends.roblox.com/v1"
STATUSES_URL = FRIENDS + "/users/{}/friends/statuses"
SEND_URL = FRIENDS + "/users/{}/request-friendship"
ACCEPT_URL = FRIENDS + "/users/{}/accept-friend-request"

MODE_MAIN = "main"      # the main account with each of the others
MODE_ALL = "all"        # every account with every other

SEND_GAP_SECONDS = 6.0      # between two sent requests
ACCEPT_GAP_SECONDS = 1.0    # before an accept
AUTO_ACCEPT_EVERY_SECONDS = 600
STATUS_CHUNK = 50           # ids per status request (Roblox refuses "too many ids")
SLOW_DOWN_WAITS = (10.0, 30.0)

# Friendship status as Roblox writes it (names, or numbers in its docs).
NOT_FRIENDS, FRIENDS_NOW, REQUEST_SENT, REQUEST_RECEIVED = "NotFriends", "Friends", "RequestSent", "RequestReceived"
_STATUS_NUMBERS = {0: NOT_FRIENDS, 1: FRIENDS_NOW, 2: REQUEST_SENT, 3: REQUEST_RECEIVED}

# Roblox error codes on the friends API.
_ALREADY_CODES = {5}            # "The target user is already a friend."
_CHECK_CODES = {14}             # "The user has not passed the captcha."
_SLOW_CODES = {9}               # "The flood limit has been exceeded."
_NO_REQUEST_CODES = {10}        # "The friend request does not exist."

# What one call came back with.
OK, ALREADY, CHECK, SIGNED_OUT, SLOW, NO_REQUEST, ERROR = (
    "ok", "already", "check", "signed_out", "slow", "no_request", "error",
)

# How a pair ended.
CONNECTED = "connected"
WERE_CONNECTED = "already"
WAITING = "waiting"         # a request is there, the accept didn't go through
NEEDS_CHECK = "check"
FAILED = "failed"
SKIPPED = "skipped"

LABELS = {
    CONNECTED: "Connected",
    WERE_CONNECTED: "Already connected",
    WAITING: "Request waiting",
    NEEDS_CHECK: "Needs a human check",
    FAILED: "Failed",
    SKIPPED: "Skipped",
}

_RUN_LOCK = threading.Lock()    # one Connect or auto-accept pass at a time
_YIELD = threading.Event()      # set by a Connect waiting on a running auto-accept pass: it stops early


@dataclass
class Reply:
    kind: str
    detail: str = ""
    data: dict = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.kind == OK


@dataclass
class PairResult:
    first: str
    second: str
    outcome: str
    detail: str = ""

    @property
    def label(self) -> str:
        return LABELS.get(self.outcome, self.outcome)


def plan(usernames: list[str], mode: str, main: str = "") -> list[tuple[str, str]]:
    """The pairs to connect, in order. MODE_MAIN puts the main account first in each pair."""
    names = list(dict.fromkeys(name for name in usernames if name))
    if mode == MODE_MAIN:
        if main not in names:
            return []
        return [(main, name) for name in names if name != main]
    return list(itertools.combinations(names, 2))


def pair_count(count: int, mode: str) -> int:
    if count < 2:
        return 0
    return count - 1 if mode == MODE_MAIN else count * (count - 1) // 2


def status_name(value) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return _STATUS_NUMBERS.get(value, "")
    text = str(value or "")
    for name in (NOT_FRIENDS, FRIENDS_NOW, REQUEST_SENT, REQUEST_RECEIVED):
        if text.lower() == name.lower():
            return name
    return ""


def _errors(response) -> list[dict]:
    try:
        errors = response.json().get("errors") or []
    except (ValueError, AttributeError):
        return []
    return [e for e in errors if isinstance(e, dict)]


def read_reply(response) -> Reply:
    """Sorts one friends-API answer into a Reply."""
    if response is None:
        return Reply(ERROR, "Roblox couldn't be reached.")
    code = response.status_code
    errors = _errors(response)
    codes = {e.get("code") for e in errors}
    message = next((str(e.get("message") or "") for e in errors if e.get("message")), "")
    if code == 200:
        try:
            body = response.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        if body.get("isCaptchaRequired"):
            return Reply(CHECK, "Roblox asked for a human check.")
        return Reply(OK, data=body)
    if code == 401:
        return Reply(SIGNED_OUT, "The saved sign-in no longer works.")
    if account_standing.is_challenge(response) or codes & _CHECK_CODES:
        return Reply(CHECK, "Roblox asked for a human check.")
    if codes & _ALREADY_CODES:
        return Reply(ALREADY)
    if code == 429 or codes & _SLOW_CODES:
        return Reply(SLOW, "Roblox asked to slow down.")
    if codes & _NO_REQUEST_CODES:
        return Reply(NO_REQUEST, "There was no request to accept.")
    return Reply(ERROR, message or f"Roblox answered HTTP {code}.")


class RobloxFriends:
    """The friends API, as one saved account. Reads the account's cookie for every call, so a
    cookie Roblox rotated in between is picked up."""

    def __init__(self, manager, stop: threading.Event | None = None):
        self.manager = manager
        self.stop_event = stop or threading.Event()

    def _cookie(self, username: str) -> str:
        data = self.manager.accounts.get(username)
        return str((data or {}).get("cookie") or "") if isinstance(data, dict) else ""

    def _call(self, username: str, method: str, url: str, *, params=None, body=None) -> Reply:
        cookie = self._cookie(username)
        if not cookie:
            return Reply(SIGNED_OUT, "No saved sign-in.")
        token = RobloxAPI.get_csrf_token(cookie) if method == "POST" else None
        waits = list(SLOW_DOWN_WAITS)
        token_retried = cookie_retried = False
        while True:
            headers = {
                "Cookie": f".ROBLOSECURITY={cookie}",
                "Referer": "https://www.roblox.com/",
                "Origin": "https://www.roblox.com",
                "Content-Type": "application/json",
            }
            if token:
                headers["X-CSRF-TOKEN"] = token
            try:
                response = _http().request(method, url, headers=headers, params=params,
                                           json=body if method == "POST" else None, timeout=12)
            except requests.RequestException as exc:
                return Reply(ERROR, f"Roblox couldn't be reached ({type(exc).__name__}).")
            fresh = response.headers.get("x-csrf-token")
            if (response.status_code == 403 and fresh and fresh != token and not token_retried
                    and not account_standing.is_challenge(response)):
                token, token_retried = fresh, True
                _remember_csrf(cookie, fresh)
                continue
            reply = read_reply(response)
            if reply.kind == SIGNED_OUT and not cookie_retried:
                # A session refresh or a rotation may have swapped the cookie in the meantime.
                newer = self._cookie(username)
                if newer and newer != cookie:
                    cookie, cookie_retried, token_retried = newer, True, False
                    token = RobloxAPI.get_csrf_token(cookie) if method == "POST" else None
                    continue
            if reply.kind == SLOW and waits:
                if self.stop_event.wait(waits.pop(0)):
                    return reply
                continue
            return reply

    def statuses(self, username: str, user_id: int, other_ids: list[int]) -> Reply:
        """data = {other id: status name}."""
        found: dict[int, str] = {}
        ids = [int(i) for i in other_ids if i]
        for start in range(0, len(ids), STATUS_CHUNK):
            chunk = ids[start:start + STATUS_CHUNK]
            reply = self._call(username, "GET", STATUSES_URL.format(int(user_id)),
                               params={"userIds": ",".join(str(i) for i in chunk)})
            if not reply:
                return reply
            for row in reply.data.get("data") or []:
                if isinstance(row, dict) and row.get("id"):
                    found[int(row["id"])] = status_name(row.get("status"))
        return Reply(OK, data=found)

    def send(self, username: str, target_id: int) -> Reply:
        return self._call(username, "POST", SEND_URL.format(int(target_id)),
                          body={"friendshipOriginSourceType": "UserProfile"})

    def accept(self, username: str, requester_id: int) -> Reply:
        return self._call(username, "POST", ACCEPT_URL.format(int(requester_id)), body={})


def account_problem(data) -> str:
    """Why an account can't take part, or ""."""
    if not isinstance(data, dict) or not data.get("cookie"):
        return "no saved sign-in"
    if data.get("cookie_valid") is False:
        return "its sign-in no longer works"
    standing = account_standing.get(data)
    if standing in (account_standing.BANNED, account_standing.LOCKED):
        return account_standing.LABELS.get(standing, standing).lower()
    return ""


def _stored_id(data) -> int:
    try:
        return int(data.get("user_id") or 0) if isinstance(data, dict) else 0
    except (TypeError, ValueError):
        return 0


def user_ids(manager, usernames: list[str], lookup: Callable[[str], int] | None = None) -> dict[str, int]:
    """Each usable account's Roblox user id. A missing id is looked up once and saved."""
    found: dict[str, int] = {}
    changed = False
    for name in usernames:
        data = manager.accounts.get(name)
        if account_problem(data):
            continue
        uid = _stored_id(data)
        if not uid:
            if lookup is not None:
                uid = int(lookup(name) or 0)
            else:
                _name, uid = RobloxAPI.get_user_info_from_api(data.get("cookie", ""))
                uid = int(uid or 0)
            if uid:
                with manager._accounts_lock:
                    data["user_id"] = uid
                changed = True
        if uid:
            found[name] = uid
    if changed:
        try:
            manager.save_accounts()
        except Exception as exc:
            print(f"[WARNING] Connections: couldn't save looked-up user ids: {type(exc).__name__}")
    return found


class ConnectJob:
    """Connects the picked accounts. `run()` blocks; call it on a worker thread.
    `on_pair(done, total, PairResult)` runs on that thread after each pair."""

    def __init__(self, manager, usernames: list[str], mode: str, main: str = "", *,
                 api=None, ids: dict[str, int] | None = None,
                 on_pair: Callable[[int, int, PairResult], None] | None = None,
                 send_gap: float = SEND_GAP_SECONDS, accept_gap: float = ACCEPT_GAP_SECONDS):
        self.manager = manager
        self.pairs = plan(usernames, mode, main)
        self._stop = threading.Event()
        self.api = api or RobloxFriends(manager, self._stop)
        self._ids = ids
        self.ids: dict[str, int] = {}
        self.on_pair = on_pair
        self.send_gap = send_gap
        self.accept_gap = accept_gap
        self.results: list[PairResult] = []
        self._checked: set[str] = set()       # asked for a human check this run: sends nothing more
        self._broken: dict[str, str] = {}     # can't take part, and why
        self._sent_once = False

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _pause(self, seconds: float) -> bool:
        """Waits; False when stopped."""
        return not self._stop.wait(seconds) if seconds > 0 else not self._stop.is_set()

    def run(self) -> list[PairResult]:
        if not _RUN_LOCK.acquire(blocking=False):
            _YIELD.set()        # an auto-accept pass holds the lock: it stops at its next step
            _RUN_LOCK.acquire()
        _YIELD.clear()
        try:
            return self._run()
        finally:
            _RUN_LOCK.release()

    def _run(self) -> list[PairResult]:
        names = list(dict.fromkeys(name for pair in self.pairs for name in pair))
        for name in names:
            problem = account_problem(self.manager.accounts.get(name))
            if problem:
                self._broken[name] = problem
        ids = self.ids = self._ids if self._ids is not None else user_ids(self.manager, names)
        for name in names:
            if name not in ids and name not in self._broken:
                self._broken[name] = "its user id couldn't be read"

        # One status read per first account covers all its pairs.
        seen: dict[tuple[str, str], str] = {}
        partners: dict[str, list[str]] = {}
        for first, second in self.pairs:
            if first not in self._broken and second not in self._broken:
                partners.setdefault(first, []).append(second)
        for first, others in partners.items():
            if self.stopped:
                break
            reply = self.api.statuses(first, ids[first], [ids[o] for o in others])
            if reply:
                for other in others:
                    seen[(first, other)] = reply.data.get(ids[other], "")
            elif reply.kind == SIGNED_OUT:
                self._broken[first] = "its sign-in no longer works"

        total = len(self.pairs)
        for first, second in self.pairs:
            if self.stopped:
                break
            result = self._pair(first, second, seen.get((first, second), ""))
            self.results.append(result)
            if self.on_pair:
                try:
                    self.on_pair(len(self.results), total, result)
                except Exception as exc:
                    print(f"[WARNING] Connections: progress update failed: {type(exc).__name__}")
        return self.results

    def _pair(self, first: str, second: str, status: str) -> PairResult:
        for name in (first, second):
            if name in self._broken:
                return PairResult(first, second, SKIPPED, f"{name}: {self._broken[name]}")
        if status == FRIENDS_NOW:
            return PairResult(first, second, WERE_CONNECTED)
        if status == REQUEST_RECEIVED:
            return self._accept(first, second, receiver=first, requester=second)
        if status == REQUEST_SENT:
            return self._accept(first, second, receiver=second, requester=first)

        directions = [(s, t) for s, t in ((first, second), (second, first)) if s not in self._checked]
        if not directions:
            return PairResult(first, second, NEEDS_CHECK, "Both accounts were asked for a human check.")
        last = Reply(CHECK)
        for sender, target in directions:
            if self._sent_once and not self._pause(self.send_gap):
                return PairResult(first, second, SKIPPED, "Stopped before sending.")
            self._sent_once = True
            last = self.api.send(sender, self.ids[target])
            if last:
                return self._accept(first, second, receiver=target, requester=sender)
            if last.kind == ALREADY:
                return PairResult(first, second, WERE_CONNECTED)
            if last.kind == CHECK:
                self._checked.add(sender)
                print(f"[WARNING] Connections: Roblox asked {sender} for a human check")
                continue
            if last.kind == SIGNED_OUT:
                self._broken[sender] = "its sign-in no longer works"
                return PairResult(first, second, FAILED, f"{sender}: {last.detail}")
            # Something else went wrong: a request may already be there either way.
            again = self.api.statuses(sender, self.ids[sender], [self.ids[target]])
            now = again.data.get(self.ids[target], "") if again else ""
            if now == FRIENDS_NOW:
                return PairResult(first, second, WERE_CONNECTED)
            if now == REQUEST_RECEIVED:
                return self._accept(first, second, receiver=sender, requester=target)
            if now == REQUEST_SENT:
                return self._accept(first, second, receiver=target, requester=sender)
            return PairResult(first, second, FAILED, f"{sender}: {last.detail}")
        return PairResult(first, second, NEEDS_CHECK, "Send it by hand; auto-accept finishes it.")

    def _accept(self, first: str, second: str, *, receiver: str, requester: str) -> PairResult:
        if not self._pause(self.accept_gap):
            return PairResult(first, second, WAITING, "Stopped before the accept.")
        reply = self.api.accept(receiver, self.ids[requester])
        if reply or reply.kind == ALREADY:
            return PairResult(first, second, CONNECTED)
        if reply.kind == SIGNED_OUT:
            self._broken[receiver] = "its sign-in no longer works"
        return PairResult(first, second, WAITING, f"{receiver} couldn't accept: {reply.detail}")


def summary(results: list[PairResult]) -> str:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.outcome] = counts.get(result.outcome, 0) + 1
    parts = [f"{counts[key]} {LABELS[key].lower()}" for key in LABELS if counts.get(key)]
    return ", ".join(parts) if parts else "nothing to do"


def accept_own_requests(manager, *, api=None, ids: dict[str, int] | None = None,
                        stop: threading.Event | None = None, gap: float = 0.5) -> list[tuple[str, str]]:
    """Every usable saved account accepts requests waiting from the user's other saved accounts
    (also from one whose own sign-in stopped working). Returns (receiver, requester) for each
    accepted. Skips the pass while a Connect runs, and gives way to a Connect that starts."""
    if not _RUN_LOCK.acquire(blocking=False):
        return []
    stop = stop or threading.Event()
    accepted: list[tuple[str, str]] = []

    def halted() -> bool:
        return stop.is_set() or _YIELD.is_set()

    try:
        api = api or RobloxFriends(manager, stop)
        usable = [name for name in list(manager.accounts) if not account_problem(manager.accounts.get(name))]
        ids = dict(ids) if ids is not None else user_ids(manager, usable)
        known = dict(ids)
        for name, data in list(manager.accounts.items()):
            uid = _stored_id(data)
            if uid and name not in known:
                known[name] = uid
        by_id = {uid: name for name, uid in known.items()}
        receivers = [name for name in usable if name in ids]
        if not receivers or len(by_id) < 2:
            return accepted
        for receiver in receivers:
            if halted():
                break
            mine = ids[receiver]
            reply = api.statuses(receiver, mine, [uid for uid in by_id if uid != mine])
            if not reply:
                continue
            for other_id, status in reply.data.items():
                if halted():
                    break
                if status != REQUEST_RECEIVED or other_id not in by_id:
                    continue
                requester = by_id[other_id]
                answer = api.accept(receiver, other_id)
                if answer or answer.kind == ALREADY:
                    accepted.append((receiver, requester))
                    print(f"[INFO] Connections: {receiver} accepted {requester}'s request")
                else:
                    print(f"[WARNING] Connections: {receiver} couldn't accept {requester}: {answer.detail}")
                stop.wait(gap)      # space the accepts out; reads go back to back
    finally:
        _RUN_LOCK.release()
    return accepted


def auto_accept_due(settings: dict, last_run: float, now: float | None = None) -> bool:
    if not settings.get("friends_auto_accept", False):
        return False
    now = time.time() if now is None else now
    return now - last_run >= AUTO_ACCEPT_EVERY_SECONDS
