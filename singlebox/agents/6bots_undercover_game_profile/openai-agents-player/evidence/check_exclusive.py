"""Read-only membership check shared by the launcher, worker and standalone diagnostic."""
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

DENIED = "BCS 未能确认小满独占本桌。请检查登录、群成员和六席身份，勿在多桌共用小满。"


def request_json(remote, method, path, *, headers, body=None, timeout=3):
    client = HTTPSConnection if remote.scheme in ("wss", "https") else HTTPConnection
    conn = client(remote.hostname, remote.port, timeout=timeout)
    try:
        conn.request(method, path, headers=headers, body=body)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Unexpected HTTP status")
        return json.loads(response.read(512 * 1024))
    finally:
        conn.close()


def bcs_get(url, token, path):
    remote = urlsplit(url)
    local = remote.hostname in ("127.0.0.1", "localhost", "::1")
    if (not remote.hostname or remote.username is not None or not token
            or not (remote.scheme == "wss" or remote.scheme == "ws" and local)):
        raise ValueError("请使用本机或加密的 BCS 地址和有效登录。")
    base = remote.path.rstrip("/").removesuffix("/ws/bot")
    return request_json(remote, "GET", base + path, headers={"Authorization": "Bearer " + token})


def membership(url, bot, token):
    """Use the player's view. A second manager's table can be invisible to the first."""
    try:
        page = bcs_get(url, token, "/groups/my?offset=0&limit=2")
        group, = page["items"]
        gid = group["group_id"]
        driver = group.get("driver_bot") or group["coordinator_bot"]
        bots = [b for b in group["participants"] if b["actor_kind"] == "bot"]
        roster = {b["bot_uuid"]: b["role"] for b in bots}
        if (page["actor_id"] == bot and type(page["offset"]) is int and page["offset"] == 0
                and type(page["total"]) is int and page["total"] == 1 and re.fullmatch(r"[\w-]+", gid)
                and group["group_strategy"] == "manager_worker" and len(bots) == len(roster) == 6
                and group.get("coordinator_bot") in (None, driver) and driver in roster and roster.get(bot) == "worker"
                and all(isinstance(k, str) and k and v == ("manager" if k == driver else "worker")
                        for k, v in roster.items())):
            return gid, roster
    except (HTTPException, KeyError, AttributeError, TypeError, ValueError):
        pass
    raise ValueError(DENIED)


def valid_session(session, group):
    return isinstance(session, str) and bool(re.fullmatch(re.escape(group) + r":[^:\s]+", session))


def table_scope(table, profiles):
    if any(b["profile"] != "undercover-" + b["source"] for b in table["bots"]):
        raise ValueError(DENIED)
    slots = {b["profile"]: json.loads((profiles / b["profile"] / ".bcs/session.json").read_text(encoding="utf-8"))
             for b in table["bots"]}
    seat = slots["undercover-player-xiaoman"]
    url, bot = seat["bcs_url"], seat["bot_uuid"]
    gid, roster = membership(url, bot, seat["token"])
    expected = {doc["bot_uuid"]: "manager" if name == "undercover-referee" else "worker"
                for name, doc in slots.items()}
    if len(table["bots"]) != 6 or expected != roster or any(doc["bcs_url"] != url for doc in slots.values()):
        raise ValueError(DENIED)
    return gid, {k: v["bot_uuid"] for k, v in slots.items()}, url


if __name__ == "__main__":
    manifest = Path("singlebox/agents/6bots_undercover_game_profile/bots.json")
    runtime = Path(os.environ.get("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    try:
        table_scope(json.loads(manifest.read_text(encoding="utf-8")), runtime / "profiles")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        sys.exit(DENIED)
    print("已核实小满仅加入这一张匹配的六席桌。请另行确认无人游戏。")
