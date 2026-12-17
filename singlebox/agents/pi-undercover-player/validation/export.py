"""Check a private referee state against BCS exports and emit only public match data."""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path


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


def gateway_finals(logs, seats, pi, records):
    """Match the BCN plugin's terminal sends to BCS deliveries, one gateway per player."""
    sends = {}
    for path in logs:
        log = path.read_text(encoding="utf8")
        bots = set(re.findall(r"Connected to BCS, bot_uuid=([^\s\x1b]+)", log))
        require(len(bots) == 1, "Expected one bot per gateway log")
        sends[bots.pop()] = set(re.findall(r"Sent V3 chat final for run_id=(\S+?) \(source=", log))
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


def export(state, session, runs, seat, logs=()):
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
    args = parser.parse_args()
    data = export(
        load(args.state),
        load(args.session),
        map(load, args.runs.glob("sm-*.json")),
        args.seat,
        args.gateway_logs,
    )
    print(json.dumps(data, ensure_ascii=False, indent=2))
