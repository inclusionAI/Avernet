"""Optional read-only check before replacing Xiaoman. Run at the Avernet root.

Exit 0 only for one visible group matching this six-bot profile. This checks
membership, not whether a game is in progress. It cannot lock remote clients.
"""
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import sys

LOCAL_BCS = {f"{scheme}://{host}:21000{path}" for scheme in ("ws", "http")
             for host in ("127.0.0.1", "localhost") for path in ("", "/ws/bot")}


def exclusive(table, profiles):
    roster = {}
    seat = None
    for bot in table["bots"]:
        doc = json.loads((profiles / bot["profile"] / ".bcs/session.json").read_text(encoding="utf-8"))
        uid = doc["bot_uuid"]
        if not isinstance(uid, str) or not uid or uid in roster or doc["bcs_url"].rstrip("/") not in LOCAL_BCS:
            return False
        roster[uid] = "manager" if bot["source"] == "referee" else "worker"
        if bot["profile"] == "undercover-player-xiaoman":
            seat = doc
    if len(roster) != 6 or list(roster.values()).count("manager") != 1 or not seat or not seat["token"]:
        return False
    client = HTTPConnection("127.0.0.1", 21000, timeout=3)
    try:
        client.request("GET", "/groups/my?offset=0&limit=2", headers={"Authorization": "Bearer " + seat["token"]})
        response = client.getresponse()
        if response.status != 200:
            return False
        page = json.loads(response.read(512 * 1024))
    finally:
        client.close()
    if (page["actor_id"] != seat["bot_uuid"] or page["offset"] != 0 or page["total"] != 1
            or len(page["items"]) != 1):
        return False
    group = page["items"][0]
    members = [b for b in group["participants"] if b["actor_kind"] == "bot"]
    driver = group.get("driver_bot") or group.get("coordinator_bot")
    return (group["group_strategy"] == "manager_worker" and roster.get(driver) == "manager"
            and len(members) == 6 and {b["bot_uuid"]: b["role"] for b in members} == roster)


if __name__ == "__main__":
    manifest = Path("singlebox/agents/6bots_undercover_game_profile/bots.json")
    runtime = Path(os.environ.get("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    try:
        ok = exclusive(json.loads(manifest.read_text(encoding="utf-8")), runtime / "profiles")
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
        ok = False
    if not ok:
        sys.exit("未能核实独占的原版六席。请检查本地 BCS、运行目录及小满参与的群，勿直接换席。")
    print("已核实小满仅加入本机这一张匹配的六席桌。请另行确认无人游戏。")
