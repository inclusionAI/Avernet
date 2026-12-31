"""Drive three local singlebox sessions via the human API and export counts only."""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[4]
PROFILE = ROOT / "singlebox/agents/6bots_undercover_game_profile"
PLAYER = "玩家推理小笛"
GROUP = r"bcs_grp_[A-Za-z0-9_-]+"
SESSION = rf"{GROUP}:[A-Za-z0-9_-]+"


class TableError(Exception):
    """Only fixed diagnostics may reach the console."""


def require(condition, message):
    if not condition:
        raise TableError(message)


def summarize(path: Path, player: str, *, expected_session=None, expected_bot=None) -> dict:
    """Never pass referee state, free text, or a raw ballot through to the report."""
    data = path.read_bytes()
    state = json.loads(data)
    sid = state["session_id"]
    require(re.fullmatch(SESSION, sid), "Invalid referee session identifier")
    require(not expected_session or sid == expected_session, "Wrong session in referee file")
    require(
        state["phase"] == "FINISHED"
        and state.get("revealed_at")
        and state["result"]["winner"] in {"civilian", "undercover"}
        and state["round"] == len(state["rounds"]) > 0,
        "Missing completed referee result and reveal",
    )
    bots = [s for s in state["seats"] if s["kind"] == "bot"]
    players = [s for s in bots if s["bot_name"] == player]
    require(
        len(bots) == 5 and len(state["seats"]) == 6 and len(players) == 1,
        "Expected one selected player at a six-seat table",
    )
    require(not expected_bot or players[0]["bot_uuid"] == expected_bot, "Wrong player identity")
    seat = players[0]["seat"]
    require(type(seat) is int and 1 <= seat <= 6, "Invalid seat")
    key = str(seat)
    counts = Counter(
        speeches=0,
        speech_violations=0,
        over_length=0,
        leaks=0,
        multiline=0,
        ballots=0,
        valid_targets=0,
        abstentions=0,
        invalid_ballots=0,
        nonstandard_ballots=0,
        pk_ballots=0,
        pk_speeches=0,
        stage_restarts=0,
    )
    for rnd in state["rounds"]:
        for pk, stage in [(False, rnd)] + ([(True, rnd["pk"])] if rnd.get("pk") else []):
            require(stage.get("tallied") is True, "Missing tally")
            counts["stage_restarts"] += sum(stage["renders"][k] - 1 for k in ("speak", "vote"))
            if seat in stage["order"]:
                speech = stage["speeches"][key]
                raw = speech["raw"]
                counts["speeches"] += 1
                counts["pk_speeches"] += pk
                counts["speech_violations"] += bool(speech["violation"])
                counts["over_length"] += len(raw) > 25
                counts["multiline"] += len(raw.splitlines()) > 1
                counts["leaks"] += speech["display"] != raw
            # PK speakers are the tied candidates, but all living players vote.
            if seat not in rnd["order"]:
                continue
            vote = stage["votes"][key]
            target = vote["target"]
            counts["ballots"] += 1
            counts["pk_ballots"] += pk
            if (
                not vote["violation"]
                and type(target) is int
                and target != seat
                and target in stage["order"]
            ):
                counts["valid_targets"] += 1
                counts["nonstandard_ballots"] += vote["raw"] != f"我投{target}号"
            elif not pk and target is None and vote["note"] == "弃权" and not vote["violation"]:
                counts["abstentions"] += 1
                counts["nonstandard_ballots"] += vote["raw"] != "我弃权"
            else:
                counts["invalid_ballots"] += 1
    require(counts["speeches"] and counts["ballots"], "Missing player evidence")
    return {
        "session": sid,
        "seat": seat,
        "winner": state["result"]["winner"],
        "rounds": len(state["rounds"]),
        "counts": dict(counts),
        "referee_sha256": hashlib.sha256(data).hexdigest(),
    }


def human_response(node: dict) -> str:
    """Deterministic test seat. Its only input is its own pending UI task."""
    text, marker, suffix = node["instruction"].rpartition("[UNDERCOVER_UI_CONTEXT_V1]")
    require(
        marker and suffix.strip().endswith("[/UNDERCOVER_UI_CONTEXT_V1]"),
        "Missing human UI context",
    )
    ctx = json.loads(suffix.strip().removesuffix("[/UNDERCOVER_UI_CONTEXT_V1]"))
    seat = ctx["seatNumber"]
    require(type(seat) is int and 1 <= seat <= 6, "Invalid human seat")
    if ctx["action"] == "speech" and node["node_id"] == f"speak_{seat}":
        clues = ("场合不同感受也会变化", "有人熟悉有人很少接触", "选择时看具体需求")
        for offset in range(len(clues)):
            clue = clues[(ctx["round"] - 1 + offset) % len(clues)]
            if len(clue) <= ctx["maxChars"] and set(ctx["word"]).isdisjoint(clue):
                return clue
        raise TableError("No safe scripted human clue")
    require(ctx["action"] == "vote" and node["node_id"] == f"vote_{seat}", "Unsupported human node")
    candidates = re.search(r"^可以投的人：([1-6]号(?:、[1-6]号)*)，不能投自己。", text, re.M)
    require(candidates, "Missing human candidates")
    for choice in candidates[1].split("、"):
        if choice != f"{seat}号":
            return f"我投{choice}"
    raise TableError("No legal human target")


def request(client, method, path, body=None):
    response = client.request(method, path, json=body)
    require(response.is_success, f"Local BCS {method} failed (HTTP {response.status_code})")
    return response.json()


def _valid_bot_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in {".", ".."}
        and value.isprintable()
        and not any(c.isspace() or c in "/\\?#%" for c in value)
    )


def preflight(client, group: str, player: str) -> tuple[str, str]:
    require(re.fullmatch(GROUP, group), "Expected a bcs_grp_… group ID")
    user = request(client, "GET", "/auth/user")["user_id"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+", user), "Expected a local human identity")
    detail = request(client, "GET", f"/groups/{group}")
    require(
        detail["id"] == group
        and detail["group_strategy"] == "manager_worker"
        and detail["status"] == "active",
        "Expected an active manager_worker group",
    )
    bots = [p for p in detail["participants"] if p["actor_kind"] == "bot"]
    managers = [p for p in bots if p["role"] == "manager"]
    workers = [p for p in bots if p["role"] == "worker"]
    selected = [p for p in workers if p.get("bot_name") == player]
    stock = json.loads((PROFILE / "bots.json").read_text(encoding="utf-8"))["bots"]
    require(
        len(bots) == 6
        and len(managers) == 1
        and len(workers) == 5
        and len(selected) == 1
        and managers[0].get("bot_name") == stock[0]["name"]
        and len({p.get("bot_name") for p in workers} & {b["name"] for b in stock[1:]}) == 4,
        "Expected original manager, four stock workers and the selected DSPy worker",
    )
    for bot in bots:
        bid = bot["bot_uuid"]
        require(_valid_bot_id(bid), "Invalid bot identifier")
        detail = request(client, "GET", f"/bots/{quote(bid, safe='')}")
        require(
            detail["bot_uuid"] == bid and detail["dynamic_status"]["status"] == "active",
            "A table member is not online",
        )
    return "human_" + user, selected[0]["bot_uuid"]


def respond(client, sid: str, actor: str, handled: set) -> None:
    messages = request(client, "GET", f"/sessions/{sid}/messages?limit=40")
    for message in messages:
        meta = (message.get("metadata") or {}).get("state_machine") or {}
        if (
            message.get("sender") != "bcs_state_machine"
            or meta.get("event") != "human_input_prompt"
            or actor not in meta["assignee_actor_ids"]
        ):
            continue
        run, node_id = meta["run_id"], meta["node_id"]
        require(
            re.fullmatch(r"sm-[a-f0-9-]+", run) and re.fullmatch(r"(speak|vote)_[1-6]", node_id),
            "Unexpected human task",
        )
        if (run, node_id) in handled:
            continue
        base = f"/state-machine-runs/{run}"
        pending = request(client, "GET", f"{base}/pending-human-nodes")
        # History is a discovery hint. Only a still-pending node can trigger a response.
        for node in pending:
            if node["node_id"] == node_id:
                request(
                    client,
                    "POST",
                    f"{base}/nodes/{node_id}/respond",
                    {"content": human_response(node)},
                )
                handled.add((run, node_id))
                break


def play(client, group: str, actor: str, index: int, timeout: int) -> str:
    launched = request(
        client,
        "POST",
        f"/groups/{group}/sessions",
        {
            "session_title": f"DSPy 混合验证 {index}",
            "group_context_delivery": "inject",
            "message_view_scope": "participant",
        },
    )
    sid = launched["session_id"]
    require(re.fullmatch(SESSION, sid) and sid.split(":")[0] == group, "Wrong group for session")
    print(f"Game {index}: {sid}", file=sys.stderr, flush=True)
    base = f"/sessions/{sid}"
    joined = request(
        client,
        "PATCH",
        f"{base}/members/{actor}",
        {"mode": "present", "message_view_scope": "participant"},
    )
    humans = [p for p in joined["participants"] if p["actor_kind"] == "human"]
    require(
        len(humans) == 1
        and humans[0]["bot_uuid"] == actor
        and humans[0]["mode"] == "present"
        and humans[0]["message_view_scope"] == "participant",
        "Human seat was not isolated",
    )
    started = request(client, "POST", f"{base}/chat", {"message": "开始"})
    require(started.get("delivered"), "Start was not delivered")
    handled = set()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session = request(client, "GET", base)
        require(session["session_id"] == sid, "Wrong session in BCS response")
        if session["status"] == "completed":
            return sid
        require(session["status"] == "running", "Session did not complete normally")
        respond(client, sid, actor, handled)
        time.sleep(3)
    raise TableError("Game timed out. Inspect the current session before starting another.")


def report(games: list[dict], source: str) -> dict:
    require(len({g["session"] for g in games}) == len(games), "Duplicate game session")
    totals = Counter()
    for game in games:
        totals.update(game["counts"])
    return {"source": source, "games": games, "totals": dict(totals)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--group", help="Dedicated singlebox mixed group ID")
    mode.add_argument(
        "--summarize",
        nargs=3,
        type=Path,
        metavar="FILE",
        help="Read three already-revealed referee files offline",
    )
    parser.add_argument("--dry-run", action="store_true", help="GET checks only, no games")
    parser.add_argument("--timeout", type=int, default=1800, help="Seconds per game")
    root = Path(os.getenv("STANDALONE_OPENCLAW_ROOT", ROOT / ".standalone-openclaw"))
    parser.add_argument(
        "--state-dir", type=Path, default=root / "profiles/undercover-referee/undercover-game"
    )
    args = parser.parse_args()
    player = os.getenv("DSPY_BOT_NAME", PLAYER).strip()
    if args.summarize:
        if args.dry_run:
            parser.error("--dry-run requires --group")
        games = [summarize(path, player) for path in args.summarize]
        print(json.dumps(report(games, "referee-files-only"), indent=2))
        return
    url = os.getenv("BCS_URL", "http://127.0.0.1:21000").strip()
    address = urlsplit(url)
    require(
        address.scheme == "http"
        and address.hostname in {"127.0.0.1", "localhost", "::1"}
        and address.username is None
        and address.path in {"", "/"}
        and not address.query
        and not address.fragment
        and args.timeout > 0,
        "Use local HTTP BCS and a positive timeout",
    )
    with httpx.Client(base_url=url, timeout=20, trust_env=False) as client:
        actor, bot = preflight(client, args.group, player)
        require(args.state_dir.parent.is_dir(), "Check the referee profile or --state-dir")
        if args.dry_run:
            print("Local BCS identity, mixed roster, bot status and profile directory checked.")
            return
        Path(".state").mkdir(exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="mixed-", dir=".state"))
        print(f"Reports: {folder}", file=sys.stderr, flush=True)
        games = []
        for i in range(1, 4):
            sid = play(client, args.group, actor, i, args.timeout)
            path = args.state_dir / (sid.replace(":", "_") + ".json")
            games.append(summarize(path, player, expected_session=sid, expected_bot=bot))
            result = report(games, "local-bcs-scripted-human")
            (folder / f"game-{i}.json").write_text(
                json.dumps(games[-1], indent=2), encoding="utf-8"
            )
        (folder / "summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result["totals"], indent=2))


if __name__ == "__main__":
    try:
        main()
    except TableError as exc:
        sys.exit(str(exc))
    except httpx.ConnectError:
        sys.exit("Connection failed. Start singlebox BCS and check BCS_URL.")
    except (OSError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit(f"{type(exc).__name__}: check local BCS, profile directory and referee schema")
