"""
utils/whats_new.py
What changed in each version, in plain words, for the bell in the title bar. The bell shows a
red dot until the notes of the running version have been opened once (ui setting
`whats_new_seen` holds the last version seen).

Keep each entry short: a title that says what the user gets, and one or two sentences on
when it helps and where to find it.
"""

from __future__ import annotations

# version -> list of (title, text); newest version first.
NOTES: dict[str, list[tuple[str, str]]] = {
    "1.12.0": [
        (
            "Connect your accounts",
            ("Make your accounts Roblox connections of each other in one go: one main account with "
            "the others, or everyone with everyone. Right-click an account > Connect Accounts, or "
            "Settings > Data & Security."),
        ),
        (
            "Accept requests between your accounts",
            ("Turn it on in Settings > Data & Security and each account accepts connection requests "
            "from your other saved accounts every 10 minutes. Requests from anyone else are left alone."),
        ),
    ],
    "1.11.1": [
        (
            "One client per account",
            ("Joining with an account that is already in that game leaves it running instead of "
            "opening a second copy that signs the first one out. Sending it somewhere else closes "
            "the old client first, and a second click while it is still starting is ignored."),
        ),
        (
            "Multi Roblox turns on right after Windows starts",
            ("Roblox's own tray app starts with Windows. NIGHT MANAGER now waits for it to close "
            "before turning on Multi Roblox, so you no longer get \"Roblox is still running\"."),
        ),
        (
            "No more freeze with Discord logging on",
            ("Two background tasks could wait on each other while writing to the log and freeze "
            "the window. Fixed."),
        ),
    ],
    "1.11.0": [
        (
            "Clients restart before memory runs out",
            ("After a few hours Roblox clients hold a lot of memory, and a new one can crash while "
            "it loads. NIGHT MANAGER now restarts the background client using the most memory and "
            "puts it back in the same server. It's on by default: Settings > Memory & CPU."),
        ),
        (
            "A heads-up before a launch that won't fit",
            ("When memory is low as you launch, you can restart a long-running client first instead "
            "of watching the new one crash."),
        ),
        (
            "You're told when a client crashes while loading",
            ("Before, it just disappeared. Now you see which account it was and how full the PC's "
            "memory was."),
        ),
        (
            "Simpler Settings",
            ("Nine clear categories, one line of help on every setting, and rarely used tools folded "
            "away in Advanced. The search box still finds everything."),
        ),
    ],
}


def notes_for(version: str) -> list[tuple[str, str]]:
    return list(NOTES.get(version, []))


def unread(version: str, seen: str) -> bool:
    """The bell's red dot: there are notes for this version and they haven't been opened."""
    return bool(NOTES.get(version)) and str(seen or "") != version
