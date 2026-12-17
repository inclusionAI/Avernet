"""Rebuild public matches with the repository referee and the real TypeScript player."""

import io
import json
import os
import runpy
import subprocess
import tempfile
from argparse import ArgumentParser, Namespace
from contextlib import redirect_stdout
from math import ceil
from pathlib import Path
from statistics import median

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT.parent / "6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py"
)
ref = runpy.run_path(str(SCRIPT))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def initial_state(game, session):
    # The public archive deliberately cannot reconstruct the original secret words.
    words = {"civilian": "枫叶", "undercover": "银杏"}
    seats = []
    for n in range(1, 7):
        role = "undercover" if n == game["undercover"] else "civilian"
        seats.append(
            {
                "seat": n,
                "display": f"玩家{n}",
                "bot_name": f"玩家{n}",
                "bot_uuid": f"bot-{n}",
                "kind": "human" if n == game["human"] else "bot",
                "binding": f"seat{n}",
                "word": words[role],
                "role": role,
                "alive": True,
            }
        )
    check(
        len({game["human"], game["pi"]}) == 2
        and all(game[key] in range(1, 7) for key in ("pi", "undercover", "human")),
        "Bad seat map",
    )
    return {
        "session_id": session,
        "group_id": "replay",
        "human_actor_id": "human",
        "referee_uuid": "referee",
        "version": ref["STATE_VERSION"],
        "phase": "AWAIT_START",
        "config": ref["DEFAULT_CONFIG"],
        "words": words,
        "seats": seats,
        "round": 0,
        "rounds": [],
        "pending_ping": None,
        "result": None,
    }


def deliver(worker, session, nodes, node, public, upstream, responses):
    instruction = nodes[node]["instruction"]
    body = (
        f"[State Machine Task]\nnode_id: {node}\ndisplay_name: {nodes[node]['display_name']}\n\n"
        f"[Input]\n{public}\n\n[Upstream Outputs]\n{upstream or '(none)'}\n\n[Instruction]\n{instruction}"
    )
    worker.stdin.write(json.dumps({"session": session, "content": body, "responses": responses}) + "\n")
    worker.stdin.flush()
    line = worker.stdout.readline()
    check(line, f"{session} {node} player stopped")
    return json.loads(line)


def run_stage(worker, game, session, stage, kind):
    info = ref[f"prepare_{kind}_run"](session, False)
    definition = yaml.safe_load(Path(info["yaml_path"]).read_text(encoding="utf8"))
    nodes = definition["runtime"]["state_machine"]["nodes"]
    public = Path(info["input_path"]).read_text(encoding="utf8")
    pk = info["phase"].startswith("PK_")
    check((info["round"], pk) == (stage["round"], stage["pk"]), "Unexpected round or PK")
    voting = kind == "vote"
    outputs = dict(stage["ballots" if voting else "speeches"])
    seat = str(game["pi"])
    node = f"{kind}_{seat}"
    upstream = ""
    if voting and nodes["vote_start"]["assignee"]["binding"] == f"seat{seat}":
        opening = deliver(worker, session, nodes, "vote_start", public, "", [])
        check(opening in nodes["vote_start"]["instruction"], "Wrong vote_start announcement")
        upstream = f"[vote_start]\n{opening}"
    check((node in nodes) == (seat in outputs), "Pi assignment missing or unexpected")
    if node in nodes:
        if not voting:
            upstream = "\n\n".join(
                f"[speak_{n}]\n{outputs[n]}" for n in sorted(outputs, key=int) if int(n) < int(seat)
            )
        replies = [outputs[seat]]
        if session == "replay:fixture" and pk:
            replies = (["我弃权", "我投2号"] if voting else ["银杏", "长" * 26]) + replies
        answer = deliver(worker, session, nodes, node, public, upstream, replies)
        check(answer == outputs[seat], f"Changed {node} output")
        outputs[seat] = answer
    args = Namespace(
        session=session,
        json=json.dumps(outputs),
        flag=[],
        round=info["round"],
        stage="pk" if pk else "regular",
        attempt=info["attempt"],
    )
    with redirect_stdout(io.StringIO()) as buf:
        ref["cmd_votes_set" if voting else "cmd_speeches_set"](args)
    result = json.loads(buf.getvalue())
    rows = result["votes" if voting else "speeches"]
    pi = next((row for row in rows if str(row["seat"]) == seat), None)
    if pi:
        check(not pi["violation"] and pi["text"] == outputs[seat], f"Invalid {node} output")
        if voting:
            check(pi["target_seat"] or (not pk and pi["note"] == "弃权"), "Unparsed ballot")
        elif session != "replay:fixture":
            report = stage["piSpeechCheck"]
            check(
                report["chars"] == len(outputs[seat]) and report["overLimit"] == (len(outputs[seat]) > 25),
                "Speech length mismatch",
            )
    if voting:
        counts = {str(row["seat"]): row["votes"] for row in result["counts"]}
        eliminated = (result["eliminated"] or {}).get("seat")
        check((counts, eliminated) == (stage["counts"], stage["eliminated"]), "Tally mismatch")
    return int(pi is not None)


def replay(worker, game, label, session):
    ref["save_state"](initial_state(game, session))
    speeches = ballots = 0
    for stage in game["stages"]:
        speeches += run_stage(worker, game, session, stage, "speak")
        ballots += run_stage(worker, game, session, stage, "vote")
    state = ref["load_state"](session)
    check(state["phase"] == "FINISHED" and state["result"]["winner"] == game["winner"], "Wrong final result")
    check(speeches and ballots, "Missing Pi decisions")
    print(f"{label}  Pi speeches {speeches}  ballots {ballots}  winner {game['winner']}  FINISHED")
    return speeches, ballots


def summarize(games, speeches, parsed):
    stages = [s for game in games for s in game["stages"]]
    checks = [s["piSpeechCheck"] for s in stages if "piSpeechCheck" in s]
    votes = [s["ballots"][str(g["pi"])] for g in games for s in g["stages"] if str(g["pi"]) in s["ballots"]]
    check(len(checks) == speeches and len(votes) == parsed, "Recorded and replayed totals differ")
    elapsed = sorted(s[key] for s in stages for key in ("speakMs", "voteMs") if key in s)
    for game in games:
        finals = game.get("openclawFinals")
        if not finals:
            continue
        peers = {str(n): 0 for n in range(1, 7) if n not in (game["human"], game["pi"])}
        for stage in game["stages"]:
            starter = min(int(n) for n in stage["ballots"] if int(n) != game["human"])
            for n in peers:
                peers[n] += (n in stage["speeches"]) + (n in stage["ballots"]) + (int(n) == starter)
        check(peers == finals, "Gateway final counts do not match assigned turns")
    if all(g.get("openclawFinals") for g in games):
        print(f"Recorded OpenClaw finals {sum(sum(g['openclawFinals'].values()) for g in games)}")
    check(len(elapsed) == len(votes) + len(checks) and elapsed and elapsed[0] >= 0, "Bad node timings")
    print(
        f"Archived games {len(games)}  completed runs {2 * len(stages)}  "
        f"discarded runs {sum(len(g['discarded']) for g in games)}"
    )
    print(
        f"Pi speeches {len(checks)}  over limit {sum(c['overLimit'] for c in checks)}  "
        f"recorded leaks {sum(c['leak'] for c in checks)}  flagged {sum(c['flagged'] for c in checks)}"
    )
    print(f"Parsed ballots {parsed}/{len(votes)}  abstentions {votes.count('我弃权')}")
    print(
        f"Recorded Pi node latency (ms)  median {median(elapsed):g}  p95 {elapsed[ceil(0.95 * len(elapsed)) - 1]}"
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("records", nargs="*", type=Path, help="Public game files from validation/export.py")
    args = parser.parse_args()
    records = args.records or sorted((ROOT / "validation/openclaw").glob("game-*.json"))
    if not args.records:
        check(len(records) >= 3, "Missing archived matches")
    with tempfile.TemporaryDirectory() as directory:
        os.environ["BOT_DATA_DIR"] = directory
        with subprocess.Popen(
            ["node", "--experimental-strip-types", "test/replay.ts"],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf8",
        ) as worker:
            try:
                fixture = json.loads((ROOT / "test/fixture.json").read_text(encoding="utf8"))
                replay(worker, fixture, "synthetic PK", "replay:fixture")
                seen = set()
                games = []
                speeches = parsed = 0
                for i, path in enumerate(records):
                    game = json.loads(path.read_text(encoding="utf8"))
                    check(game["session"] not in seen, "Duplicate match")
                    seen.add(game["session"])
                    spoke, voted = replay(worker, game, path.stem, f"replay:{i:08x}")
                    speeches += spoke
                    parsed += voted
                    games.append(game)
            finally:
                worker.stdin.close()
            check(worker.wait(timeout=15) == 0, "Player exited unsuccessfully")
            summarize(games, speeches, parsed)


if __name__ == "__main__":
    main()
