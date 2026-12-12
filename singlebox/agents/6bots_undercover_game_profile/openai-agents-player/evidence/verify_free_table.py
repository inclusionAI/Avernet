"""Replay Xiaoman's published ballots with the stock referee. Uses only the standard library."""

import argparse
from collections import Counter
from datetime import datetime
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


def verify_public_speeches(game):
    """Bind shareable speech text to the recorded SDK delivery and the room's speech workflow."""
    graphs = {graph["run"]: graph for graph in game["graphs"]}
    seen = set()
    for delivery in game["sdk_speech_deliveries"]:
        if "public_speech" not in delivery:
            continue
        text = delivery["public_speech"]
        graph = graphs.get(delivery["run"])
        node = delivery["node"]
        if (not isinstance(text, str) or not text.strip() or len(text) != delivery["sdk_chars"]
                or hashlib.sha256(text.encode("utf-8")).hexdigest() != delivery["sdk_text_sha256"]):
            raise ValueError("Published speech differs from the captured SDK artifact")
        if (not graph or graph["kind"] != "speak" or node != f"speak_{game['seat']}"
                or node not in graph["node_ids"] or graph["round"] != delivery["round"]
                or graph["nodes"].get("completed", 0) == 0 or not delivery["sdk_final_matches_bcs_delivery"]
                or (delivery["run"], node) in seen):
            raise ValueError("Published speech does not match its completed SDK delivery and workflow")
        if len(text) > 25 and not delivery["source_violation"]:
            raise ValueError("A published speech over 25 characters must record a source violation")
        seen.add((delivery["run"], node))


def verify_role_admissions(data):
    """Rebuild the shipped role fingerprints and check which native and SDK seats each model served."""
    profile = HERE.parents[1]
    bots = json.loads((profile / "bots.json").read_text(encoding="utf-8"))["bots"]
    files, native = {}, {}
    for bot in bots:
        source, role = bot["source"], bot["profile"]
        folder = profile / source
        skills = [p for p in (folder / "skills").rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        for path in [folder / "AGENTS.md", *skills]:
            files[path.relative_to(profile).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        if role != "undercover-player-xiaoman":
            native[role] = data["model"] if role == "undercover-referee" else data["player_model"]
    digest = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    role_inputs = {"roles": len(bots), "files": len(files), "sha256": digest, "before_session": True}
    for room in data["sessions"]:
        admission = room.get("admission") or {}
        if (admission.get("openclaw_role_models") != native or admission.get("sdk_model") != data["player_model"]
                or admission.get("original_role_inputs") != role_inputs):
            raise ValueError(f"{room['session_suffix']}: admitted role files or seat models differ from the recorded setup")


def verify_stock(data, parse_vote):
    """Reconcile finished rooms, and all counted votes when the series includes unfinished-room node IDs."""
    completed = []
    sessions = data["sessions"]
    if len({game["session_suffix"] for game in sessions}) != len(sessions):
        raise ValueError("A stock session was counted more than once")
    planned = data.get("protocol", {}).get("planned_rooms")
    if planned is not None and [g["number"] for g in sessions] != list(range(1, planned + 1)):
        raise ValueError("Stock rooms differ from the registered sequence")
    protocol = data.get("protocol", {})
    if "ordered_labels" in protocol:
        labels = protocol["ordered_labels"]
        if len(set(labels)) != planned or [g["registered_label"] for g in sessions] != labels:
            raise ValueError("Stock room identities differ from the preregistered order")
        declared = datetime.fromisoformat(protocol["declared_on_pr_at"].replace("Z", "+00:00"))
        if declared.tzinfo is None:
            raise ValueError("Preregistration needs an absolute timestamp")
        previous = int(declared.timestamp() * 1000)
        for game in sessions:
            created, starts = game["session_created_at_ms"], game["human_start_at_ms"]
            if (type(created) is not int or created <= previous or len(starts) != game["starts"]
                    or len(starts) > 1 or any(type(stamp) is not int or stamp < created for stamp in starts)):
                raise ValueError("Recorded room creation or start does not follow preregistration")
            previous = created
    if any("admission" in game for game in sessions):
        files = data["worker_sha256"]
        expected = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        for game in sessions:
            admission = game.get("admission") or {}
            if admission.get("release") != data["release"] or admission.get("sdk_files_sha256") != expected:
                raise ValueError("A room was admitted with different SDK files or a different player release")
    if "player_model" in data:
        verify_role_admissions(data)
    elif any("openclaw_role_models" in (game.get("admission") or {}) for game in sessions):
        raise ValueError("Seat-specific admission requires a recorded player model")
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
        if "ordered_labels" in protocol:
            verify_public_speeches(game)
            opening = game.get("opening_observation")
            if opening is not None:
                lengths = opening["public_host_reply_chars"]
                ack = opening.get("verified_public_acknowledgment")
                if (opening["session_suffix"] != sid or opening["public_host_messages"] != len(lengths)
                        or not 0 <= opening["public_no_reply_markers"] <= lengths.count(len("NO_REPLY"))
                        or (ack and (ack["session_suffix"] != sid or ack["timestamp_ms"] < game["session_created_at_ms"]
                                     or len(ack["public_text"]) not in lengths))):
                    raise ValueError(f"{sid}: the opening observation differs from its public room")
            if "native_loop_guard" in protocol:
                observation = game.get("native_tool_observation") or {}
                if (game.get("native_loop_guard_verified_before_session") is not True
                        or observation.get("session_suffix") != sid
                        or observation.get("loop_guard") != protocol["native_loop_guard"]
                        or observation.get("original_tool_policy_matches_direct_control") is not True):
                    raise ValueError(f"{sid}: the observed host configuration differs from preregistration")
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


def verify_receipt_pair(lines, export):
    if (len(lines) != 2 or lines[0] != lines[1] or [len(line) for line in lines] != export["line_bytes"]
            or [hashlib.sha256(line).hexdigest() for line in lines] != export["line_sha256"]):
        raise ValueError("The two captured receipt lines do not match the export")
    receipt = json.loads(lines[0])
    if (receipt["sdk_finals"] != 2 or not 0 < receipt["speech_chars"] <= 25 or receipt["speech_violations"] != 0
            or receipt["vote"] not in ("我投1号", "我投2号", "我弃权")):
        raise ValueError("The receipt differs from the two-node practice contract")
    timing = receipt["timing"]
    start, sent, end = (timing[key] for key in ("session_created_at_ms", "run_created_at_ms", "run_completed_at_ms"))
    if (any(type(value) is not int for value in (start, sent, end)) or not 0 < start <= sent <= end
            or timing["elapsed_seconds"] != (end - start) / 1000
            or timing["within_30_minutes"] is not (end - start <= 1800000)):
        raise ValueError("BCS timestamps disagree with the reported onboarding time")
    return receipt


def verify_first_use(record, transcript):
    """Recompute the two receipt fingerprints and the server and operator timings."""
    receipt = verify_receipt_pair(transcript.splitlines(), record["receipt_export"])
    if not record["same_receipt_on_separate_terminal_reread"] or receipt != record["actual_receipt"]:
        raise ValueError("The published onboarding summary differs from the captured receipt")
    clock = record["wall_clock"]

    def local_time(key):
        return datetime.fromisoformat(f"{clock['day']}T{clock[key]}")

    started = local_time("command_start")
    received = local_time("first_receipt_after_restore")
    checked = local_time("independent_readback_and_six_statuses")
    if (not started <= received <= checked
            or (received - started).total_seconds() != clock["seconds_command_to_restoration_and_receipt"]
            or (checked - started).total_seconds() != clock["seconds_command_to_final_check"]):
        raise ValueError("Operator timestamps disagree with the reported time to receipt and verification")
    return receipt


def verify_owner_use(record, transcript):
    """Cross-check the owner's three actual runs and the timing of the first visible receipt."""
    cases = record["attempts"]
    lines = transcript.splitlines()
    if len(cases) != 3 or len(lines) != 2 * len(cases) or len({case["run"] for case in cases}) != len(cases):
        raise ValueError("The self-provisioned table needs all three distinct practice runs")
    def instant(value):
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Operator clocks need an explicit time zone")
        return stamp

    for i, case in enumerate(cases):
        receipt = verify_receipt_pair(lines[2 * i:2 * i + 2], case["receipt_export"])
        times = {key: instant(value) for key, value in case["events_utc"].items()}
        done = datetime.fromtimestamp(receipt["timing"]["run_completed_at_ms"] / 1000, tz=times["command_started"].tzinfo)
        if (receipt["run"] != case["run"] or not times["command_started"] <= done
                <= times["first_visible_receipt"] <= times["independent_reread"]):
            raise ValueError("The owner readback does not follow the recorded command and BCS completion")
        if i == 0:
            start = {key: instant(value) for key, value in record["events_utc"].items()}
            if not start["first_readme"] <= start["six_registered"] <= start["group_ready"] <= times["command_started"]:
                raise ValueError("Owner first use preceded table setup")
            intervals = {
                "first_read_to_first_bcs_complete": done - start["first_readme"],
                "first_read_to_first_visible_receipt": times["first_visible_receipt"] - start["first_readme"],
                "six_and_group_ready_to_first_visible_receipt": times["first_visible_receipt"] - start["group_ready"],
                "first_join_command_to_independent_recheck": times["independent_reread"] - times["command_started"],
            }
            if {key: value.total_seconds() for key, value in intervals.items()} != record["elapsed_seconds"]:
                raise ValueError("Owner end-to-end durations disagree with the original clocks")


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
        followup = json.loads((HERE / "stock-followup.json").read_text(encoding="utf-8"))
        for registered in followup["series"]:
            series.append((registered, f"{registered['release'][:8]} {registered['model']} "
                                      f"({', '.join(registered['protocol']['ordered_labels'])})"))
        cold = json.loads((HERE / "cold-onboarding.json").read_text(encoding="utf-8"))
        first_use = verify_first_use(cold, (HERE / "cold-onboarding-receipts.jsonl").read_bytes())
        print(f"Simulated first use: {first_use['run']}, two identical receipts, "
              f"{first_use['timing']['elapsed_seconds']:.3f}s on BCS, "
              f"{cold['wall_clock']['seconds_command_to_final_check']:.3f}s through independent verification.")
        owner = cold["self_provisioned"]
        verify_owner_use(owner, (HERE / owner["receipt_file"]).read_bytes())
        print(f"Self-provisioned first use through the first visible receipt: "
              f"{owner['elapsed_seconds']['first_read_to_first_visible_receipt']:.3f}s from the README, "
              f"{owner['elapsed_seconds']['six_and_group_ready_to_first_visible_receipt']:.3f}s from the ready group. "
              "All three receipt pairs match.")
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
            if "ordered_labels" in data.get("protocol", {}):
                unaided = sum(game["fully_closed"] and game["starts"] == 1 and game["recovery"] == 0
                              for game in data["sessions"])
                print(f"Preregistered rooms completed after one start with zero recovery messages: "
                      f"{unaided}/{len(data['sessions'])}.")
                interrupted = [game["session_suffix"] for game in data["sessions"] if game.get("interruption")]
                if interrupted:
                    print(f"Observation interrupted before a result in {len(interrupted)} room(s): {', '.join(interrupted)}.")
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
