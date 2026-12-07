"""Replay Xiaoman's published ballots with the stock referee. Uses only the standard library."""

import argparse
from collections import Counter
import json
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
REFEREE = HERE.parents[1] / "referee/skills/undercover-game-referee/scripts/undercover.py"


def adjudicate(parse_vote, key, voter, alive, candidates, ballot, recorded_target):
    if voter not in alive or len(alive) != len(set(alive)):
        raise ValueError(f"{key}: inconsistent living seats")
    if key[2] == "pk" and candidates and len(set(candidates)) == len(candidates) >= 2 and set(candidates).issubset(alive):
        speakers = candidates
    elif key[2] == "regular" and candidates is None:
        speakers = alive
    else:
        raise ValueError(f"{key}: inconsistent stage or PK candidates")
    state = {
        "seats": [{"seat": seat, "alive": True, "kind": "bot", "bot_uuid": f"seat-{seat}"} for seat in alive],
        "rounds": [{"pk": {"order": candidates}} if key[2] == "pk" else {}],
    }
    target, reason = parse_vote(state, voter, ballot)
    expected = (None, "弃权") if recorded_target is None else (recorded_target, None)
    if (target, reason) != expected:
        raise ValueError(f"{key}: referee parsed {target!r}, {reason!r}")
    return speakers


def verify_stock(data, parse_vote):
    """Reconcile each stock-table SDK ballot with its finished BCS vote and speech workflows."""
    completed = []
    sessions = data["sessions"]
    if len({game["session_suffix"] for game in sessions}) != len(sessions):
        raise ValueError("A stock session was counted more than once")
    totals = Counter()
    for game in sessions:
        sid, voter = game["session_suffix"], game["seat"]
        closed = game["phase"] == "FINISHED" and game["status"] == "completed"
        if closed != game["fully_closed"]:
            raise ValueError(f"{sid}: inconsistent terminal states")
        if not closed:
            continue
        completed.append(sid)
        graphs = game["graphs"]
        if not graphs or not game["all_graphs_completed"]:
            raise ValueError(f"{sid}: closed game has no completed workflow inventory")
        for graph in graphs:
            names = graph["node_ids"]
            if (graph["status"] != "completed" or len(set(names)) != len(names)
                    or graph["nodes"] != {"completed": len(names)}):
                raise ValueError(f"{sid}: inconsistent completed node inventory")
        deliveries = {item["run"]: item for item in game["vote_evidence"]}
        if (len(deliveries) != len(game["vote_evidence"])
                or len({entry["run"] for entry in graphs}) != len(graphs)):
            raise ValueError(f"{sid}: duplicate run or SDK delivery")
        counts = Counter()
        ballot_index = 0
        for index, tally in enumerate(graphs):
            names = tally["node_ids"]
            if f"vote_{voter}" not in names:
                continue
            proof = deliveries.pop(tally["run"], None)
            if not index or proof is None or ballot_index >= len(game["ballots"]):
                raise ValueError(f"{sid}: missing speech workflow, ballot or SDK delivery")
            ballot = game["ballots"][ballot_index]
            ballot_index += 1
            speakers = seats_in(graphs[index - 1]["node_ids"], "speak_", {"collect"})
            alive = seats_in(names, "vote_", {"tally", "vote_start"})
            if (proof["node"] != f"vote_{voter}" or proof["sent_final"] is not True
                    or proof["artifact"] != ballot["ballot"] or proof["seat"] != ballot["target"]):
                raise ValueError(f"{sid}: SDK delivery differs from the recorded ballot")
            if "round" in tally and (tally["round"] != ballot["round"] or proof["round"] != ballot["round"]
                                     or proof["stage"] != ballot["stage"] or proof["referee_display"] != proof["artifact"]):
                raise ValueError(f"{sid}: the live SDK ballot and recorded referee round or result disagree")
            stage = ballot["stage"]
            if stage == "regular" and speakers != alive:
                raise ValueError(f"{sid}: regular speakers differ from the active seats")
            key = sid, ballot["round"], stage
            adjudicate(parse_vote, key, voter, alive, speakers if stage == "pk" else None,
                       ballot["ballot"], ballot["target"])
            if ballot["target"] is not None and (not proof["sources"] or proof["sources"][0]["seat"] != ballot["target"]):
                raise ValueError(f"{key}: missing public evidence for the selected seat")
            counts["valid_votes" if ballot["target"] is not None else "abstentions"] += 1
            counts["speeches"] += int(voter in speakers)
        if deliveries or ballot_index != len(game["ballots"]):
            raise ValueError(f"{sid}: unmatched SDK delivery or published ballot")
        counts["speech_violations"] = game["actions"]["speech_violations"]
        if counts != Counter(game["actions"]):
            raise ValueError(f"{sid}: player totals differ from the live record")
        totals.update(counts)
        totals["completed_nodes"] += sum(len(graph["node_ids"]) for graph in graphs)
        totals["recovery_messages"] += game["recovery"]
    summary = data["totals_finished_only"]
    published = Counter(summary["worker"])
    published.update({name: summary[name] for name in ("completed_nodes", "recovery_messages")})
    if len(completed) != summary["games"] or totals != published:
        raise ValueError("Completed stock games differ from the published summary")
    return completed, totals


def seats_in(nodes, prefix, controls):
    seats = [int(n[len(prefix):]) for n in nodes if n.startswith(prefix) and n[len(prefix):].isdigit()]
    if not seats or {f"{prefix}{n}" for n in seats} | controls != set(nodes):
        raise ValueError("Unexpected nodes in the recorded speech or vote workflow")
    return sorted(seats)


def verify(games, turns, parse_vote):
    by_turn = {(row["session"], row["round"], row["stage"]): row for row in turns}
    if len(by_turn) != len(turns):
        raise ValueError("duplicate session, round and stage")
    totals = Counter()
    for game in games:
        sid = game["session"]
        counts = Counter()
        for recorded in game["ballots"]:
            stage = recorded["stage"]
            key = sid, recorded["round"], stage
            row = by_turn.pop(key, None)
            if row is None or row["ballot"] != recorded["ballot"]:
                raise ValueError(f"{key}: ballot missing or different from the live record")
            if "target" in recorded and row["target"] != recorded["target"]:
                raise ValueError(f"{key}: target differs from the live tally")
            voter, alive = row["voter"], row["alive"]
            candidates = row.get("pk_candidates")
            target = row["target"]
            speakers = adjudicate(parse_vote, key, voter, alive, candidates, row["ballot"], target)
            sources = row.get("sources", [])
            if (target is None and sources) or (target is not None and (not sources or sources[0]["seat"] != target)):
                raise ValueError(f"{key}: lead citation and adjudicated target disagree")
            counts["abstentions" if target is None else "valid_votes"] += 1
            speech = row["speech"]
            if (speech is not None) != (voter in speakers):
                raise ValueError(f"{key}: speech and assigned seats disagree")
            if speech is not None:
                if not speech["text"] or (len(speech["text"]) > 25 and not speech["violation"]):
                    raise ValueError(f"{key}: displayed speech and length ruling disagree")
                counts["speeches"] += 1
                counts["speech_violations"] += int(speech["violation"] is not None)
        if counts != Counter(game["python_player"]):
            raise ValueError(f"{sid}: recounted totals disagree with the live record")
        totals.update(counts)
    if by_turn:
        raise ValueError(f"unmatched turns: {list(by_turn)}")
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stock-referee", action="store_true", help="replay both recorded stock-referee series separately")
    mode.add_argument("--model-referee", action="store_true", help="replay the local Qwen3 mixed tables")
    args = parser.parse_args()
    parse_vote = runpy.run_path(str(REFEREE))["parse_vote"]
    if args.stock_referee:
        history = json.loads((HERE / "grounded-games.json").read_text(encoding="utf-8"))
        current = json.loads((HERE / "stock-acceptance.json").read_text(encoding="utf-8"))["ordinary_ollama_followup"]
        for data, label in ((history, history["player_commit"][:8]),
                            (current, "Qwen3.5 9B (" + current["worker_sha256"]["player.py"][:12] + ")")):
            completed, counts = verify_stock(data, parse_vote)
            vote_unit = "vote" if counts["valid_votes"] == 1 else "votes"
            abstain_unit = "abstention" if counts["abstentions"] == 1 else "abstentions"
            print(f"{len(completed)}/{len(data['sessions'])} stock-referee games completed on {label}. "
                  f"{counts['valid_votes']} valid {vote_unit}, {counts['abstentions']} explicit {abstain_unit}, "
                  f"{counts['speeches']} speech assignments, {counts['speech_violations']} recorded speech violations, "
                  f"{counts['completed_nodes']} completed nodes, {counts['recovery_messages']} recovery messages.")
            print("Completed rooms: " + ", ".join(completed))
        raise SystemExit(0)
    if args.model_referee:
        installations = json.loads((HERE / "model-referee.json").read_text(encoding="utf-8"))["final_installations"]
        games = [
            {"session": game["session_suffix"], "ballots": game["ballots"], "python_player": game["sdk_player"]}
            for installation in installations for game in installation["games"]
        ]
        turns_file = "model-referee-turns.jsonl"
    else:
        release = json.loads((HERE / "referee-continuation.json").read_text(encoding="utf-8"))["release"]
        games, turns_file = release["sessions"], "free-table-turns.jsonl"
    turns = [json.loads(line) for line in (HERE / turns_file).read_text(encoding="utf-8").splitlines()]
    counts = verify(games, turns, parse_vote)
    violation_label = "violation" if counts["speech_violations"] == 1 else "violations"
    print(f"{len(games)} games, {len(turns)} ballots: {counts['valid_votes']} votes, "
          f"{counts['abstentions']} explicit abstentions, {counts['speeches']} public speeches, "
          f"{counts['speech_violations']} recorded speech {violation_label}.")
