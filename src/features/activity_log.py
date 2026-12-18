"""
features/activity_log.py
What happened to the clients and accounts, kept on this PC for 14 days: games joined, drops,
rejoins, give-ups, outages, the PC sleeping, sign-in trouble. The Activity window reads it,
"While you were away" and the Night report sum it up, and it can be exported as CSV.

One JSON object per line in AccountManagerData/activity_log.jsonl. Only account names, kinds
and short plain-words details go in: never a cookie, ticket, link code or log line.
"""

from __future__ import annotations

import csv
import json
import os
import threading
import time

from utils.app_paths import get_data_dir

KEEP_SECONDS = 14 * 24 * 3600
_MAX_ROWS = 20_000
_PATH = os.path.join(get_data_dir(), "activity_log.jsonl")
_LOCK = threading.RLock()
_rows: list[dict] | None = None
_pruned_at = 0.0

# kind -> label shown in the Activity window
KINDS = {
    "joined": "Joined a game",
    "dropped": "Dropped",
    "rejoined": "Rejoined",
    "gave_up": "Not rejoined",
    "outage": "Outage",
    "recovered": "Back after outage",
    "slept": "PC slept",
    "standing": "Account needs a look",
    "signin": "Sign-in trouble",
    "closed_all": "Closed all clients",
    "waiting": "Waiting for room",
    "guarded": "Closed by memory guard",
    "recycled": "Restarted to free memory",
    "connections": "Connections",
}


def _load_locked() -> list[dict]:
    global _rows
    if _rows is not None:
        return _rows
    rows: list[dict] = []
    cutoff = time.time() - KEEP_SECONDS
    try:
        with open(_PATH, "r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and float(row.get("at", 0) or 0) >= cutoff:
                    rows.append(row)
    except OSError:
        pass
    _rows = rows[-_MAX_ROWS:]
    return _rows


def _rewrite_locked(rows: list[dict]) -> None:
    temp = _PATH + ".tmp"
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(temp, _PATH)
    except OSError as exc:
        print(f"[WARNING] Could not tidy the activity log: {exc}")


def _prune_locked(now: float) -> None:
    global _pruned_at
    if now - _pruned_at < 3600:
        return
    _pruned_at = now
    rows = _load_locked()
    cutoff = now - KEEP_SECONDS
    kept = [row for row in rows if float(row.get("at", 0) or 0) >= cutoff][-_MAX_ROWS:]
    if len(kept) != len(rows):
        rows[:] = kept
        _rewrite_locked(kept)


def record(kind: str, account: str = "", detail: str = "") -> None:
    """Adds one line. Safe from any thread; never raises."""
    row = {"at": round(time.time(), 1), "kind": kind, "account": account or "",
           "detail": (detail or "")[:200]}
    try:
        with _LOCK:
            rows = _load_locked()
            rows.append(row)
            if len(rows) > _MAX_ROWS:
                del rows[: len(rows) - _MAX_ROWS]
            os.makedirs(os.path.dirname(_PATH), exist_ok=True)
            with open(_PATH, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            _prune_locked(row["at"])
    except Exception as exc:
        print(f"[WARNING] Could not write the activity log: {type(exc).__name__}: {exc}")


def record_once(kind: str, account: str = "", detail: str = "", within: float = 90.0) -> bool:
    """Like record, unless the same kind for the same account was written in the last
    `within` seconds (the tracker and Auto-Rejoin can both see one drop). True if written."""
    cutoff = time.time() - within
    with _LOCK:
        for row in reversed(_load_locked()):
            if float(row.get("at", 0) or 0) < cutoff:
                break
            if row.get("kind") == kind and row.get("account") == (account or ""):
                return False
        record(kind, account, detail)
    return True


def entries(since: float = 0.0, account: str = "", kinds: set[str] | None = None) -> list[dict]:
    """Rows newest first, filtered."""
    out = []
    # Walks back from the newest under the lock, so a short window doesn't copy every row.
    with _LOCK:
        for row in reversed(_load_locked()):
            if float(row.get("at", 0) or 0) < since:
                break
            if account and row.get("account") != account:
                continue
            if kinds and row.get("kind") not in kinds:
                continue
            out.append(dict(row))
    return out


def clear() -> None:
    with _LOCK:
        global _rows
        _rows = []
        _rewrite_locked([])


def export_csv(path: str, rows: list[dict]) -> int:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time", "kind", "account", "detail"])
        for row in rows:
            writer.writerow([
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(row.get("at", 0) or 0))),
                KINDS.get(row.get("kind", ""), row.get("kind", "")),
                row.get("account", ""),
                row.get("detail", ""),
            ])
    return len(rows)


def summary(since: float) -> dict:
    """What happened since `since`: per account {"dropped", "rejoined", "gave_up"} counts and
    the gave-up details, plus outages, sleeps and accounts that need a look."""
    accounts: dict[str, dict] = {}
    outages = 0
    slept = 0
    standing: list[str] = []
    for row in reversed(entries(since)):
        kind = row.get("kind")
        name = row.get("account") or ""
        if kind in ("dropped", "rejoined", "gave_up") and name:
            stats = accounts.setdefault(name, {"dropped": 0, "rejoined": 0, "gave_up": 0, "notes": []})
            stats[kind] += 1
            if kind == "gave_up" and row.get("detail"):
                stats["notes"].append(row["detail"])
        elif kind == "outage":
            outages += 1
        elif kind == "slept":
            slept += 1
        elif kind in ("standing", "signin") and name:
            standing.append(f"{name}: {row.get('detail', '')}".strip(": "))
    return {"accounts": accounts, "outages": outages, "slept": slept, "standing": standing}


def summary_text(since: float, limit: int = 15) -> str:
    """The summary as a few plain lines ('' when nothing happened)."""
    data = summary(since)
    lines = []
    if data["outages"]:
        lines.append(f"Roblox or the connection went down {data['outages']} time(s).")
    if data["slept"]:
        lines.append(f"The PC slept {data['slept']} time(s).")
    for name, stats in sorted(data["accounts"].items(), key=lambda item: -item[1]["dropped"])[:limit]:
        parts = []
        if stats["dropped"]:
            parts.append(f"{stats['dropped']} drop(s)")
        if stats["rejoined"]:
            parts.append(f"{stats['rejoined']} rejoin(s)")
        if stats["gave_up"]:
            parts.append("not rejoined: " + "; ".join(dict.fromkeys(stats["notes"]))[:120])
        if parts:
            lines.append(f"{name}: " + ", ".join(parts))
    extra = len(data["accounts"]) - limit
    if extra > 0:
        lines.append(f"... and {extra} more account(s).")
    for line in dict.fromkeys(data["standing"]):
        lines.append(f"Needs a look: {line}")
    return "\n".join(lines)
