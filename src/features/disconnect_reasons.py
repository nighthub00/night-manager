"""
features/disconnect_reasons.py
Roblox's disconnect codes in plain words, and what Auto-Rejoin does about each one.

A client's log names why it left a server ("Sending disconnect with reason: 277",
"Connection closed by server for reason: RCC: 288 (DisconnectServerShutdown)"). The code at the
end of that line decides the rejoin:

- REJOIN: join again (the same server is fine after connection trouble).
- BACK_OFF: join again, but wait at least 90 s first (Roblox or the network needs time).
- TO_PLACE: the server is gone or refused the account: join the game on another server.
- NEVER: rejoining can't help or would make it worse (banned from the game, signed in
  somewhere else, left on purpose): Auto-Rejoin stops for that account and says why.

Codes and policies follow RoALT's research (MIT, github.com/inspectsoftware/RoALT,
instances/reasons.rs).
"""

from __future__ import annotations

from dataclasses import dataclass

REJOIN = "rejoin"
BACK_OFF = "back_off"
TO_PLACE = "to_place"
NEVER = "never"

# The shortest wait before a BACK_OFF rejoin.
BACK_OFF_SECONDS = 90.0

# Auto-Rejoin's own reason for a client that sits in no server while its window stays open.
STUCK = "stuck: Roblox says it isn't in a server"


@dataclass(frozen=True)
class Entry:
    policy: str
    same_server_ok: bool
    outage: bool
    what: str
    todo: str
    fix: str = ""    # "anti_afk" | "start_place" | ""


_ENTRIES: dict[int, Entry] = {}


def _add(codes, policy, same_server_ok, outage, what, todo, fix=""):
    entry = Entry(policy, same_server_ok, outage, what, todo, fix)
    for code in codes:
        _ENTRIES[code] = entry


_add((17, 279), BACK_OFF, True, True, "failed to connect",
     "Roblox couldn't reach the server. Auto-Rejoin waits longer before it tries again. If it "
     "keeps happening, check your internet connection or VPN.")
_add((260, 261, 262, 266, 277), REJOIN, True, True, "connection lost",
     "The connection to the server dropped. Auto-Rejoin joins again. If it happens often, check "
     "your internet connection or VPN.")
_add((264, 273), NEVER, False, False, "signed in elsewhere",
     "This account joined a game from another device or client, so Auto-Rejoin leaves it. Don't "
     "play one account in two places at once.")
_add((267,), REJOIN, False, False, "kicked by the game",
     "The game removed this account, for example with a kick or its own ban. Auto-Rejoin joins "
     "again. If it keeps happening, check the game's rules.")
_add((268,), BACK_OFF, False, False, "unexpected client behaviour",
     "Roblox flagged the client. Auto-Rejoin waits longer before it joins again. Close any tool "
     "that changes the Roblox client.")
_add((271, 274, 288), TO_PLACE, False, False, "the server shut down",
     "The server closed. Auto-Rejoin joins the game on another server.")
_add((275,), TO_PLACE, False, False, "Roblox maintenance",
     "Roblox shut the server down for maintenance. Auto-Rejoin joins the game on another server.")
_add((278,), REJOIN, True, False, "idle for 20 minutes",
     "Roblox removes players who are idle for 20 minutes. Turn on Anti AFK so this client stays "
     "active.", "anti_afk")
_add((280,), REJOIN, True, False, "outdated Roblox version",
     "Roblox released an update. Auto-Rejoin joins again once it is installed.")
_add((285,), NEVER, False, False, "left the game",
     "The player left the game, so Auto-Rejoin leaves it.")
_add((524,), TO_PLACE, False, False, "not allowed to join",
     "This server doesn't let this account in, for example a private server or an age limit. "
     "Auto-Rejoin joins the game's public servers instead.", "start_place")
_add((529,), BACK_OFF, True, True, "a Roblox service problem",
     "Roblox's servers have a problem. Auto-Rejoin waits longer before it tries again. If it "
     "lasts, check status.roblox.com.")
_add((600,), NEVER, False, False, "banned from this experience",
     "The game banned this account, so Auto-Rejoin leaves it. Check the game's rules or its "
     "appeal page.")
_add((610,), TO_PLACE, False, False, "couldn't join the server",
     "That server couldn't be joined. Auto-Rejoin joins the game on another server.")
_add((769, 770, 771, 772), TO_PLACE, False, False, "teleport failed",
     "A teleport to another server failed. Auto-Rejoin joins the game again.")
_add((773,), TO_PLACE, False, False, "teleport failed",
     "Another client changed this one's sign-in during a teleport. Auto-Rejoin joins the game "
     "again.")

_STUCK_ENTRY = Entry(
    REJOIN, False, False, "stuck out of a server",
    "The client sat quiet while Roblox said this account wasn't in a server, so it counted as a "
    "disconnect. Auto-Rejoin joins again.",
)


def code_of(reason: str | None) -> int | None:
    """The number at the end of a reason line ("... reason: 277", "... 288 (Shutdown)")."""
    text = (reason or "").strip()
    head, sep, tail = text.rpartition(" (")
    if sep and tail.endswith(")"):
        text = head
    last = text.rsplit(" ", 1)[-1] if text else ""
    return int(last) if last.isdigit() and len(last) <= 4 else None


def entry_of(reason: str | None) -> Entry | None:
    if not reason:
        return None
    if reason == STUCK:
        return _STUCK_ENTRY
    code = code_of(reason)
    return _ENTRIES.get(code) if code is not None else None


def policy(reason: str | None) -> str:
    entry = entry_of(reason)
    return entry.policy if entry else REJOIN


def same_server_ok(reason: str | None) -> bool:
    entry = entry_of(reason)
    return entry is None or entry.same_server_ok


def is_outage(reason: str | None) -> bool:
    """Whether a drop with this reason looks like Roblox or the connection going down (as
    opposed to a kick, a shutdown or the player's own doing). No reason at all counts."""
    if not reason:
        return True
    entry = entry_of(reason)
    if entry is not None:
        return entry.outage
    if code_of(reason) is not None:
        return False
    lower = reason.lower()
    return "lost connection" in lower and "kick" not in lower


def plain(reason: str | None) -> str:
    """'connection lost (277)', or the line itself when the code is unknown."""
    entry = entry_of(reason)
    if entry is None:
        return (reason or "").strip()
    code = code_of(reason)
    return f"{entry.what} ({code})" if code is not None else entry.what


def advice(reason: str | None) -> tuple[str, str, str] | None:
    """(what happened, what to do, fix key) for a known reason, else None."""
    entry = entry_of(reason)
    return (entry.what, entry.todo, entry.fix) if entry else None
