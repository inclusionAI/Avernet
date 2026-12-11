"""Replay Xiaoman's published ballots with the stock referee. Uses only the standard library."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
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


def stock_ballots(game, parse_vote):
    """Re-adjudicate recorded votes. A live workflow can have a delivery awaiting tally."""
    sid, voter = game["session_suffix"], game["seat"]
    closed, graphs = game["fully_closed"], game["graphs"]
    deliveries = {item["run"]: item for item in game["vote_evidence"]}
    if len(deliveries) != len(game["vote_evidence"]) or len({g["run"] for g in graphs}) != len(graphs):
        raise ValueError(f"{sid}: duplicate run or SDK delivery")
    counts = Counter()
    ballot_index = 0
    for index, tally in enumerate(graphs):
        names = tally["node_ids"]
        if len(set(names)) != len(names) or sum(tally["nodes"].values()) != len(names):
            raise ValueError(f"{sid}: inconsistent node inventory")
        if closed and (tally["status"] != "completed" or tally["nodes"] != {"completed": len(names)}):
            raise ValueError(f"{sid}: closed game has incomplete nodes")
        if f"vote_{voter}" not in names:
            continue
        proof = deliveries.pop(tally["run"], None)
        if proof is None:
            if closed:
                raise ValueError(f"{sid}: missing SDK delivery")
            continue
        if proof["node"] != f"vote_{voter}" or proof["sent_final"] is not True:
            raise ValueError(f"{sid}: SDK did not finalize this vote node")
        if not closed and proof["referee_display"] is None:
            if proof["same_counted_ballot"]:
                raise ValueError(f"{sid}: a pending delivery has no recorded referee decision")
            continue
        if index == 0 or ballot_index >= len(game["ballots"]):
            raise ValueError(f"{sid}: missing speech workflow or recorded ballot")
        ballot = game["ballots"][ballot_index]
        ballot_index += 1
        if proof["artifact"] != ballot["ballot"] or proof["seat"] != ballot["target"]:
            raise ValueError(f"{sid}: SDK delivery differs from the recorded ballot")
        if "round" in tally and (tally["round"] != ballot["round"] or proof["round"] != ballot["round"]
                                 or proof["stage"] != ballot["stage"] or proof["referee_display"] != proof["artifact"]
                                 or proof["same_counted_ballot"] is not True):
            raise ValueError(f"{sid}: the live SDK ballot and recorded referee round or result disagree")
        stage = ballot["stage"]
        speakers = seats_in(graphs[index - 1]["node_ids"], "speak_", {"collect"})
        alive = seats_in(names, "vote_", {"tally", "vote_start"})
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
    return counts


def verify_stock(data, parse_vote):
    """Reconcile finished rooms, and all counted votes when the series includes unfinished-room node IDs."""
    completed = []
    sessions = data["sessions"]
    if len({game["session_suffix"] for game in sessions}) != len(sessions):
        raise ValueError("A stock session was counted more than once")
    planned = data.get("protocol", {}).get("planned_rooms")
    if planned is not None and [g["number"] for g in sessions] != list(range(1, planned + 1)):
        raise ValueError("Stock rooms differ from the registered sequence")
    expected_rules = data.get("original_rule_sha256")
    if expected_rules is None and any("rule_checks" in game for game in sessions):
        raise ValueError("Recorded rule checks require the original rule fingerprints")
    if expected_rules is not None:
        original = REFEREE.parents[1]
        files = [original / "SKILL.md", REFEREE, *sorted((original / "references").glob("*.md"))]
        shipped = {f.relative_to(original).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
        if expected_rules != shipped:
            raise ValueError("The recorded original rules differ from this checkout")
    totals, all_actions = Counter(), Counter()
    all_attempts = data.get("totals_all_attempts")
    for game in sessions:
        sid = game["session_suffix"]
        closed = game["phase"] == "FINISHED" and game["status"] == "completed"
        if expected_rules is not None:
            observed = game["rule_checks"]
            if (observed["samples"] < 2 or observed["first"] != expected_rules
                    or set(observed["last"]) != set(expected_rules)
                    or (observed["last"] != expected_rules and not observed["changed_during_observation"])
                    or (closed and observed["changed_during_observation"])):
                raise ValueError(f"{sid}: the original rule files could not be verified")
            receipt = game["result_receipt"]
            if closed:
                if (not receipt or not game["same_result_on_reread"] or receipt["result_verified"] is not True
                        or receipt["session_suffix"] != sid or receipt["winner"] != game["winner"]
                        or receipt["bcs_status"] != game["status"] or receipt["referee_phase"] != game["phase"]
                        or not re.fullmatch(r"[0-9a-f]{64}", receipt["result_sha256"])):
                    raise ValueError(f"{sid}: the live result receipt differs from the recorded game")
            elif receipt or game["same_result_on_reread"]:
                raise ValueError(f"{sid}: an unfinished game cannot claim a verified result")
        if closed != game["fully_closed"]:
            raise ValueError(f"{sid}: inconsistent terminal states")
        if not closed and all_attempts is None:
            continue  # Earlier evidence only has the node roster for finished rooms.
        counts = stock_ballots(game, parse_vote)
        actions = Counter(game["actions"])
        for field in ("valid_votes", "abstentions", "invalid_votes"):
            if counts[field] != actions[field]:
                raise ValueError(f"{sid}: counted ballots differ from the referee record")
        all_actions.update(actions)
        if not closed:
            continue
        if not game["graphs"] or not game["all_graphs_completed"]:
            raise ValueError(f"{sid}: closed game has no completed workflow inventory")
        completed.append(sid)
        counts["speech_violations"] = actions["speech_violations"]
        if counts != actions:
            raise ValueError(f"{sid}: player totals differ from the live record")
        totals.update(counts)
        totals["completed_nodes"] += sum(len(graph["node_ids"]) for graph in game["graphs"])
        totals["recovery_messages"] += game["recovery"]
    summary = data["totals_finished_only"]
    published = Counter(summary["worker"])
    published.update({name: summary[name] for name in ("completed_nodes", "recovery_messages")})
    if len(completed) != summary["games"] or totals != published:
        raise ValueError("Completed stock games differ from the published summary")
    if all_attempts is not None:
        if (all_attempts["sessions"] != len(sessions) or Counter(all_attempts["worker"]) != all_actions
                or all_attempts["first_workflows"] != sum(bool(g["graphs"]) for g in sessions)
                or all_attempts["recovery_messages"] != sum(g["recovery"] for g in sessions)
                or all_attempts["normal_human_actions"] != sum(g["normal_human_actions"] for g in sessions)):
            raise ValueError("Stock attempts differ from the published all-room summary")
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
    mode.add_argument("--stock-referee", action="store_true", help="replay the recorded stock-referee settings separately")
    mode.add_argument("--model-referee", action="store_true", help="replay the local Qwen3 mixed tables")
    args = parser.parse_args()
    parse_vote = runpy.run_path(str(REFEREE))["parse_vote"]
    if args.stock_referee:
        history = json.loads((HERE / "grounded-games.json").read_text(encoding="utf-8"))
        evidence = json.loads((HERE / "stock-acceptance.json").read_text(encoding="utf-8"))
        current = evidence["ordinary_ollama_followup"]
        series = [(history, history["player_commit"][:8]),
                  (current, "Qwen3.5 9B direct (" + current["worker_sha256"]["player.py"][:12] + ")")]
        if "manager_history_window" in evidence:
            series.append((evidence["manager_history_window"], "Qwen3.5 9B with dmHistoryLimit=1 configured (ignored for these session keys)"))
        if "effective_manager_window" in evidence:
            series.append((evidence["effective_manager_window"], "Qwen3.5 9B with a one-turn referee input relay"))
        december = json.loads((HERE / "stock-dec11.json").read_text(encoding="utf-8"))
        release = december["clean_tables"]
        series.append((release, release["release"][:8] + " with one fresh table per room"))
        for data, label in series:
            completed, counts = verify_stock(data, parse_vote)
            vote_unit = "vote" if counts["valid_votes"] == 1 else "votes"
            abstain_unit = "abstention" if counts["abstentions"] == 1 else "abstentions"
            print(f"{len(completed)}/{len(data['sessions'])} stock-referee games completed on {label}.")
            if completed:
                print(f"Finished rooms only: {counts['valid_votes']} valid {vote_unit}, "
                      f"{counts['abstentions']} explicit {abstain_unit}, {counts['speeches']} speech assignments, "
                      f"{counts['speech_violations']} recorded speech violations, {counts['completed_nodes']} completed nodes, "
                      f"{counts['recovery_messages']} recovery messages.")
            print("Completed rooms: " + (", ".join(completed) or "none"))
            if "totals_all_attempts" in data:
                all_rooms = data["totals_all_attempts"]
                votes = all_rooms["worker"]
                scope = "Across this room" if all_rooms["sessions"] == 1 else f"Across all {all_rooms['sessions']} rooms"
                print(f"{scope}: counted SDK votes "
                      f"(valid={votes.get('valid_votes', 0)}, explicit abstentions={votes.get('abstentions', 0)}). "
                      f"First workflows: {all_rooms['first_workflows']}.")
        shared = december["shared_table_attempts"]
        print(f"{len(shared['sessions'])} earlier attempts on a shared deployment were recorded separately "
              "because the running referee script changed.")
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
    if args.model_referee:
        example = json.loads((HERE / "stock-dec11.json").read_text(encoding="utf-8"))["optional_model_selected_table"]
        finished, latest = verify_stock(example, parse_vote)
        print(f"{len(finished)}/{len(example['sessions'])} games completed with the separately tested "
              f"{example['release'][:8]} model-selected referee, {latest['completed_nodes']} completed nodes, "
              f"finished-game SDK votes: valid={latest['valid_votes']}, explicit abstentions={latest['abstentions']}.")
