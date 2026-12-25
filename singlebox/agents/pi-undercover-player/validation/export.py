"""Check a private referee state against BCS exports and emit only public match data."""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:10]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def leaks(text, word):
    return (
        word in text
        or all(c in text for c in word)
        or any(word[i : i + 2] in text for i in range(len(word) - 1))
    )


def gateway(path):
    log = path.read_text(encoding="utf8")
    bots = set(re.findall(r"Connected to BCS, bot_uuid=([^\s\x1b]+)", log))
    require(len(bots) == 1, "Expected one bot per gateway log")
    return bots.pop(), set(re.findall(r"Sent V3 chat final for run_id=(\S+?) \(source=", log))


def gateway_finals(logs, seats, pi, records):
    """Match the BCN plugin's terminal sends to BCS deliveries, one gateway per player."""
    sends = dict(map(gateway, logs))
    counts = {}
    for seat in seats:
        if seat["kind"] != "bot" or seat["seat"] == pi:
            continue
        bot = seat["bot_uuid"]
        requests = [
            node["delivery_request_id"]
            for record in records
            for node in record["nodes"]
            if node.get("assignee_bot_id") == bot
        ]
        require(requests and set(requests) <= sends.get(bot, set()), "Missing OpenClaw final")
        counts[str(seat["seat"])] = len(requests)
    return counts


class Move(NamedTuple):
    action: str
    start: int
    end: int
    text: str


def host_moves(transcript, sid):
    """Read only the referee_move tool in the local test gateway's JSONL format."""
    allowed = {"deal", "open-round", "open-vote", "speeches-set", "votes-set", "close", "check"}
    calls, actions, rejected = {}, [], []
    seen = set()
    sessions = set()
    for line in transcript.read_text(encoding="utf8").splitlines():
        msg = json.loads(line).get("message", {})
        if msg.get("role") == "user":
            for block in msg["content"]:
                sessions.update(re.findall(r"^\* 会话ID: (\S+)$", block.get("text", ""), re.MULTILINE))
        if msg.get("role") == "assistant":
            for block in msg["content"]:
                if block["type"] == "toolCall" and block["name"] == "referee_move":
                    require(block["id"] not in seen, "Duplicate host tool call")
                    seen.add(block["id"])
                    action = block["arguments"]["action"]
                    require(action in allowed, "Unknown host action")
                    calls[block["id"]] = (action, msg["timestamp"])
        if msg.get("role") != "toolResult" or msg["toolName"] != "referee_move":
            continue
        require(msg["toolCallId"] in calls and not msg.get("isError"), "Invalid host tool result")
        action, start = calls.pop(msg["toolCallId"])
        require(action == msg["details"]["action"] and start <= msg["timestamp"], "Host action mismatch")
        text = msg["content"][0]["text"]
        if text == "REJECTED":
            rejected.append(action)
        else:
            actions.append(Move(action, start, msg["timestamp"], text))
    require(sessions == {sid} and not calls, "Incomplete host trace")
    return actions, rejected


def verify_host(state, session, records, log, transcript, deal, recovered_tally=None):
    """Correlate one local OpenClaw referee session with BCS. Never export raw messages."""
    bot, sends = gateway(log)
    require(bot == state["referee_uuid"] and state.get("revealed_at"), "Wrong referee or missing reveal")
    require(deal in ("random", "seeded"), "Specify the dealing method")
    actions, rejected = host_moves(transcript, state["session_id"])
    require(records and len(actions) == 2 + 2 * len(records), "Incomplete host trace")
    first, last = actions[0], actions[-1]
    require(first.action == "deal" and session["created_at"] <= first.start, "Missing deal")
    require(last.action == "close" and last.start <= session["completed_at"] <= last.end, "Missing close")
    previous = first.end
    verified, recovered = [], []
    for i, record in enumerate(records):
        run = record["run"]
        opening, settlement = actions[1 + 2 * i : 3 + 2 * i]
        op, submit, terminal = (
            ("open-vote", "votes-set", "tally") if i % 2 else ("open-round", "speeches-set", "collect")
        )
        require((opening.action, settlement.action) == (op, submit), "Unexpected host action")
        require(
            run["created_by"] == bot and previous <= opening.start <= run["created_at"] <= opening.end,
            "Run outside host call",
        )
        node = next((n for n in record["nodes"] if n["node_id"] == terminal), None)
        require(node and node["run_id"] == run["run_id"], "Missing or mismatched host node")
        require(node["assignee_bot_id"] == bot and node["delivery_request_id"] in sends, "Missing host final")
        sends.remove(node["delivery_request_id"])
        if run["run_id"] == recovered_tally:
            # A gateway can close a node with NO_REPLY before the referee has counted the ballots.
            # Never credit a later recovery as a successful in-node settlement.
            require(
                terminal == "tally" and node["artifact_text"] == "NO_REPLY"
                and opening.end <= node["started_at"] <= node["completed_at"] < settlement.start,
                "Unexpected tally recovery",
            )
            recovered.append(digest(run["run_id"]))
            previous = settlement.end
            continue
        require(
            opening.end <= node["started_at"] <= settlement.start <= settlement.end <= node["completed_at"]
            and settlement.text == node["artifact_text"],
            "Host settlement mismatch",
        )
        previous = node["completed_at"]
        verified.append(digest(run["run_id"]))
    require(previous <= last.start, "Host closed before tally")
    require(not recovered_tally or recovered, "Unknown recovered tally")
    evidence = {"deal": deal, "verifiedRuns": verified, "rejectedActions": rejected}
    if recovered:
        evidence["recoveredTallies"] = recovered
    return evidence


def export(state, session, runs, seat, logs=(), *, host=None):
    sid = state["session_id"]
    require(session["session_id"] == sid and session["status"] == "completed", "Session not closed")
    require(
        state["phase"] == "FINISHED"
        and state["config"]
        == {"players": 6, "undercover": 1, "difficulty": "medium", "max_rounds": 6, "reveal_role": False},
        "Expected default game",
    )
    bot = next(s["bot_uuid"] for s in state["seats"] if s["seat"] == seat and s["kind"] == "bot")
    records = sorted((x for x in runs if x["run"]["session_id"] == sid), key=lambda x: x["run"]["created_at"])
    ids = [x["run"]["run_id"] for x in records]
    require(len(ids) == len(set(ids)), "Duplicate run")
    finished, discarded = [], []
    for record in records:
        run = record["run"]
        if run["status"] == "completed":
            finished.append(record)
        else:
            require(run["status"] in ("aborted", "failed"), "Unsettled run")
            discarded.append(
                {"run": digest(run["run_id"]), "round": run["input"]["round"], "status": run["status"]}
            )
    finals = gateway_finals(logs, state["seats"], seat, finished) if logs else {}
    evidence = verify_host(state, session, finished, *host) if host else None
    stages = []
    key = str(seat)
    for rnd in state["rounds"]:
        for pk, stage in [(False, rnd), (True, rnd.get("pk"))]:
            if not stage:
                continue
            public = {"round": rnd["round"], "pk": pk}
            for kind, source, field in [("speak", "speeches", "speeches"), ("vote", "votes", "ballots")]:
                require(finished, "Missing completed run")
                record = finished.pop(0)
                run = record["run"]
                require(run["input"]["round"] == rnd["round"], "Round mismatch")
                nodes = {n["node_id"]: n for n in record["nodes"]}
                rows = stage[source]
                expected = {f"{kind}_{n}" for n in rows}
                expected.update(["vote_start", "tally"] if kind == "vote" else ["collect"])
                require(
                    len(nodes) == len(record["nodes"])
                    and set(nodes) == expected
                    and all(n["status"] == "completed" for n in nodes.values()),
                    "Incomplete node set",
                )
                for player in state["seats"]:
                    node_id = f"{kind}_{player['seat']}"
                    if player["kind"] == "bot" and node_id in nodes:
                        require(nodes[node_id]["assignee_bot_id"] == player["bot_uuid"], "Wrong assignee")
                public[kind + "Run"] = digest(run["run_id"])
                if evidence and public[kind + "Run"] in evidence.get("recoveredTallies", []):
                    require(
                        kind == "vote" and all(
                            nodes[f"vote_{n}"]["artifact_text"] == row["raw"] for n, row in rows.items()
                        ),
                        "Recovered ballots differ from BCS",
                    )
                public[field] = {k: v["display"] for k, v in rows.items()}
                if key not in rows:
                    continue
                node = nodes[f"{kind}_{key}"]
                row = rows[key]
                text = node["artifact_text"].strip()
                require(node["assignee_bot_id"] == bot and text == row["raw"], "BCS and referee disagree")
                public[kind + "Ms"] = node["completed_at"] - node["started_at"]
                if kind == "speak":
                    public["piSpeechCheck"] = {
                        "chars": len(text),
                        "overLimit": len(text) > 25,
                        "leak": any(leaks(text, w) for w in state["words"].values()),
                        "flagged": bool(row["violation"]),
                    }
                else:
                    # Keep the exact Pi ballot. A normalized display alone can hide invalid formatting.
                    require(
                        re.fullmatch(r"我投[1-6]号|我弃权", text)
                        and text == row["display"]
                        and not row["violation"]
                        and (
                            text == f"我投{row['target']}号"
                            or (not pk and row["note"] == "弃权" and text == "我弃权")
                        ),
                        "Invalid Pi ballot",
                    )
            public["counts"] = stage["counts"]
            public["eliminated"] = None if not pk and rnd.get("pk") else stage["eliminated"]
            stages.append(public)
    require(not finished, "Unmatched completed runs")
    result = {
        "session": digest(sid),
        "started": datetime.fromtimestamp(session["created_at"] / 1000, UTC).isoformat(),
        "durationMs": session["completed_at"] - session["created_at"],
        "pi": seat,
        "human": next(s["seat"] for s in state["seats"] if s["kind"] == "human"),
        "undercover": next(s["seat"] for s in state["seats"] if s["role"] == "undercover"),
        "winner": state["result"]["winner"],
        "openclawFinals": finals,
        "discarded": discarded,
        "stages": stages,
    }
    if evidence:
        result["openclawHost"] = evidence
    serialized = json.dumps(result, ensure_ascii=False)
    require(all(w not in serialized for w in state["words"].values()), "Secret word in public output")
    return result


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--session", required=True, type=Path)
    parser.add_argument("--runs", required=True, type=Path, help="Directory of sm-*.json query responses")
    parser.add_argument("--seat", required=True, type=int)
    parser.add_argument("--gateway-logs", nargs="+", type=Path, default=[])
    parser.add_argument("--host-log", type=Path)
    parser.add_argument("--host-transcript", type=Path)
    parser.add_argument("--deal", choices=["random", "seeded"])
    parser.add_argument("--recovered-tally", help="Explicitly mark one run settled after a NO_REPLY tally")
    args = parser.parse_args()
    host = (args.host_log, args.host_transcript, args.deal)
    if (any(host) or args.recovered_tally) and not all(host):
        parser.error("--host-log, --host-transcript and --deal must be supplied together")
    data = export(
        load(args.state),
        load(args.session),
        map(load, args.runs.glob("sm-*.json")),
        args.seat,
        args.gateway_logs,
        host=(*host, args.recovered_tally) if all(host) else None,
    )
    print(json.dumps(data, ensure_ascii=False, indent=2))
