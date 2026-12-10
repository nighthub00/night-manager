"""
features/server_list.py
Public servers of a game, for the Servers page: players, ping and frame rate per server,
a page of up to 100 at a time.
"""

from __future__ import annotations

import requests

from classes.operation_result import OperationResult

SORT_MOST, SORT_FEWEST = "Desc", "Asc"


def fetch(place_id: str, sort_order: str = SORT_MOST, cursor: str = "", cookie: str = "",
          exclude_full: bool = False) -> OperationResult:
    """One page of public servers: data = {"servers": [...], "next": cursor or ""}."""
    if not str(place_id).isdigit():
        return OperationResult.failure("SERVER_PLACE_INVALID", "No Game", "Enter a Place ID or a game link first.")
    params = {"sortOrder": sort_order, "limit": 100}
    if cursor:
        params["cursor"] = cursor
    if exclude_full:
        params["excludeFullGames"] = "true"
    headers = {"Cookie": f".ROBLOSECURITY={cookie}"} if cookie else {}
    try:
        response = requests.get(
            f"https://games.roblox.com/v1/games/{place_id}/servers/Public",
            params=params, headers=headers, timeout=12,
        )
    except requests.RequestException as exc:
        return OperationResult.failure("SERVER_LIST_FAILED", "Servers Not Loaded",
                                       f"Roblox didn't answer: {type(exc).__name__}.", retryable=True)
    if response.status_code == 429:
        return OperationResult.failure("SERVER_LIST_RATE_LIMITED", "Too Many Requests",
                                       "Roblox asked to slow down. Try again in a minute.", retryable=True)
    if response.status_code != 200:
        return OperationResult.failure("SERVER_LIST_FAILED", "Servers Not Loaded",
                                       f"Roblox answered {response.status_code}.", retryable=True)
    body = response.json() if response.content else {}
    servers = []
    for raw in body.get("data") or []:
        job_id = str(raw.get("id") or "")
        if not job_id:
            continue
        servers.append({
            "job_id": job_id,
            "playing": int(raw.get("playing") or 0),
            "max": int(raw.get("maxPlayers") or 0),
            "ping": int(raw.get("ping") or 0),
            "fps": float(raw.get("fps") or 0.0),
        })
    return OperationResult.success(data={"servers": servers, "next": str(body.get("nextPageCursor") or "")})


def room(server: dict) -> int:
    return max(0, server.get("max", 0) - server.get("playing", 0))


def invite_link(place_id: str, job_id: str) -> str:
    return f"roblox://experiences/start?placeId={place_id}&gameInstanceId={job_id}"
