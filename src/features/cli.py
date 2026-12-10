"""
features/cli.py
Command line for NIGHT MANAGER, also what desktop shortcuts run:

    NightManager.exe play --favourite "Pet Sim" --accounts alt1,alt2
    NightManager.exe play --place 123456 [--private <link>] [--job <id>] [--accounts a,b]
    NightManager.exe link "https://www.roblox.com/games/123456" [--accounts a,b]
    NightManager.exe close-all | stop-all | show

With NIGHT MANAGER already open, the command goes to that window (over the same local
pipe the single-instance check uses, open to this Windows user only) and the new process
ends. Otherwise the app starts and runs the command once the accounts are unlocked.
Without --accounts, the accounts selected in the list are used.
"""

from __future__ import annotations

import json

VERBS = ("play", "link", "close-all", "stop-all", "show")
PREFIX = b"cmd "

USAGE = """NightManager.exe play --favourite NAME|N [--accounts a,b]
NightManager.exe play --place ID [--private LINK] [--job ID] [--accounts a,b]
NightManager.exe link URL [--accounts a,b]
NightManager.exe close-all | stop-all | show"""

_OPTIONS = {
    "--place": "place", "--private": "private", "--job": "job",
    "--favourite": "favourite", "--favorite": "favourite", "--accounts": "accounts",
}


class CliError(ValueError):
    pass


def parse(args: list[str]) -> dict | None:
    """The command in `args` (argv without the program), or None when there isn't one.

    Flags the app uses itself (like --relaunched) are not commands.
    """
    words = [a for a in args if a]
    if not words or words[0].lower() not in VERBS:
        return None
    verb = words[0].lower()
    command: dict = {"cmd": verb}
    rest = words[1:]
    if verb == "link":
        if not rest or rest[0].startswith("--"):
            raise CliError("link needs a URL")
        command["link"] = rest[0]
        rest = rest[1:]
    index = 0
    while index < len(rest):
        word = rest[index]
        key = _OPTIONS.get(word.lower())
        if key is None:
            if word.startswith("--"):      # the app's own flags, e.g. --relaunched
                index += 1
                continue
            raise CliError(f"unexpected '{word}'")
        if index + 1 >= len(rest):
            raise CliError(f"{word} needs a value")
        value = rest[index + 1]
        if key == "accounts":
            command[key] = [name.strip() for name in value.split(",") if name.strip()]
        else:
            command[key] = value.strip()
        index += 2
    if verb == "play" and not (command.get("place") or command.get("favourite")):
        raise CliError("play needs --place or --favourite")
    if command.get("place") and not command["place"].isdigit():
        raise CliError("--place must be a number")
    return command


def encode(command: dict) -> bytes:
    return PREFIX + json.dumps(command, separators=(",", ":")).encode("utf-8")


def decode(data: bytes) -> dict | None:
    """A command sent by another NIGHT MANAGER process, or None for a plain "show"."""
    if not data.startswith(PREFIX):
        return None
    try:
        command = json.loads(data[len(PREFIX):].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(command, dict) or command.get("cmd") not in VERBS:
        return None
    return command


def find_favourite(favourites: list[dict], wanted: str) -> dict | None:
    """A favourite by 1-based number, exact name, or the one name that starts with it."""
    wanted = (wanted or "").strip()
    if not wanted:
        return None
    if wanted.isdigit():
        number = int(wanted)
        if 1 <= number <= len(favourites):
            return favourites[number - 1]
        match = [f for f in favourites if str(f.get("place_id")) == wanted]
        return match[0] if match else None
    lowered = wanted.lower()
    exact = [f for f in favourites if str(f.get("name", "")).lower() == lowered]
    if exact:
        return exact[0]
    starts = [f for f in favourites if str(f.get("name", "")).lower().startswith(lowered)]
    return starts[0] if len(starts) == 1 else None


def shortcut_arguments(favourite: dict, accounts: list[str]) -> str:
    """Arguments for a desktop shortcut that joins a favourite."""
    def quote(text: str) -> str:
        return '"' + text.replace('"', "") + '"'

    parts = ["play", "--place", str(favourite.get("place_id", ""))]
    if favourite.get("private_server"):
        parts += ["--private", quote(str(favourite["private_server"]))]
    if accounts:
        parts += ["--accounts", quote(",".join(accounts))]
    return " ".join(parts)
