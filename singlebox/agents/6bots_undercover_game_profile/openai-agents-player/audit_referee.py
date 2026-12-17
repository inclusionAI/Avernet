"""Compare BCN parents in local OpenClaw traces with the original referee's saved game."""
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import json
from pathlib import Path
import runpy

from referee_nodes import SESSION, adjudicate_text, delivery, submission


def observed_inputs(events, session, referee):
    parents, traces, prechecks = {}, defaultdict(set), set()
    conflicts = set()
    for event in events:
        data = event.get("data", {})
        trace = event.get("traceId") or event.get("runId")
        if event.get("type") == "model.completed" and data.get("promptErrorSource") == "precheck":
            if trace:
                prechecks.add(trace)
        if event.get("type") != "context.compiled":
            continue
        origin = delivery(data.get("prompt"))
        if not origin or (origin.session, origin.recipient) != (session, referee):
            continue
        task = submission(origin.body, origin.node)
        if not task:
            continue
        options = dict(zip(task[1][::2], task[1][1::2]))
        key = (int(options["--round"]), options["--stage"], origin.node, int(options["--attempt"]))
        values = json.loads(options["--json"])
        if key in parents and parents[key] != values:
            conflicts.add(key)
        parents[key] = values
        if trace:
            traces[key].add(trace)
    return parents, conflicts, {key for key, ids in traces.items() if ids & prechecks}


@lru_cache(maxsize=1)
def original_judge():
    script = Path(__file__).resolve().parent.parent / "referee/skills/undercover-game-referee/scripts/undercover.py"
    return runpy.run_path(str(script))


def changed_speeches(state, parents, saved, different):
    rules = original_judge()
    known = {s["seat"]: s.get("display") for s in state["seats"]}
    changes = []
    for number in different:
        seat = str(number)
        if number not in known or seat not in parents or seat not in saved:
            continue
        source = parents[seat].strip()
        _, violation = rules["check_text"](state, number, source, rules["SPEECH_MAX_CHARS"])
        changes.append({"seat": number, "source_chars": len(source), "saved_chars": len(saved[seat]["raw"]),
                        "source_violation": violation, "saved_violation": saved[seat]["violation"]})
        # Only report an exact reconstruction. Never interpret a player's text as code.
        display = known[number]
        if display and any(saved[seat]["raw"] == str({"player": name, "text": source})
                           for name in (display, f"{number}号 {display}")):
            changes[-1]["matches_history_object"] = True
        raw = saved[seat]["raw"]
        if raw and source == f"**{raw}**" and "*" not in raw:
            changes[-1]["dropped_outer_bold"] = True
    return changes


def record_matches(record, rules, state, number):
    raw = record.get("raw")
    if not isinstance(raw, str) or raw.strip() != raw:
        return False
    target, note, violation = adjudicate_text(rules, state, number, raw)
    display = f"我投{target}号" if target else ("我弃权" if note == "弃权" else "无效票")
    fields = {"target": target, "note": note, "violation": violation, "display": display}
    return all(k in record and type(record[k]) is type(v) and record[k] == v for k, v in fields.items())


def vote_outcomes(state, rnd, stage, parents):
    """Replay BCN's submitted ballots using the living seats and PK candidates at that vote."""
    saved = stage["votes"]
    living = set(rnd.get("order", []))
    if (not living or len(living) != len(rnd["order"]) or any(type(n) is not int for n in living)
            or not state.get("seats") or not state.get("words")
            or {str(seat) for seat in living} != set(parents) or set(parents) != set(saved)
            or not living <= {s["seat"] for s in state["seats"]}):
        return None
    at_vote = {**state, "seats": [{**s, "alive": s["seat"] in living} for s in state["seats"]],
               "rounds": [{} if stage is rnd else {"pk": stage}]}
    rules = original_judge()
    changed, invalid, counts = [], [], Counter()
    for number in sorted(living):
        seat = str(number)
        text = parents[seat].strip()
        target, note, _ = adjudicate_text(rules, at_vote, number, text)
        if target is not None:
            counts[str(target)] += 1
        elif note != "弃权":
            invalid.append(number)
        if (target, note == "弃权") != (saved[seat]["target"], saved[seat]["note"] == "弃权"):
            changed.append(number)
    result = {"compared_seats": len(living), "changed_seats": changed, "invalid_source_seats": invalid}
    if stage.get("tallied") is True:
        highest = max(counts.values(), default=0)
        leaders = sorted(int(n) for n, votes in counts.items() if votes == highest)
        candidates = leaders if stage is rnd and len(leaders) > 1 else []
        eliminated = leaders[0] if len(leaders) == 1 else None
        pk = stage.get("pk") or {}
        if candidates:
            # votes-set backfills the regular result only after the PK vote.
            eliminated = pk.get("eliminated") if pk.get("tallied") else None
        inconsistent = [s for s in sorted(living) if not record_matches(saved[str(s)], rules, at_vote, s)]
        result.update(expected_pk=candidates, inconsistent_records=inconsistent, tally_matches=(
            not changed and not inconsistent and stage.get("counts") == dict(counts)
            and all(type(v) is int for v in stage["counts"].values()) and stage.get("tie") is (len(leaders) != 1)
            and (pk.get("order") == candidates if candidates else not pk)
            and "eliminated" in stage and type(stage["eliminated"]) is type(eliminated)
            and stage["eliminated"] == eliminated))
    return result


def audit(state, events):
    session, referee = state["session_id"], state["referee_uuid"]
    if not isinstance(session, str) or not SESSION.fullmatch(session) or not isinstance(referee, str) or not referee:
        raise ValueError("Invalid original referee session or identity")
    parents, conflicts, prechecks = observed_inputs(events, session, referee)
    rows, tallies = [], []
    surviving = None
    for rnd in state["rounds"]:
        if rnd["round"] == 1 and state.get("seats"):
            surviving = {s["seat"] for s in state["seats"]}
        for stage_name, stage in (("regular", rnd), ("pk", rnd.get("pk") or {})):
            for kind, node, field in (("speak", "collect", "speeches"), ("vote", "tally", "votes")):
                # A retry increments the original judge's render count. Older attempts
                # cannot certify the current saved stage, even if their inputs match.
                attempt = stage.get("renders", {}).get(kind)
                if type(attempt) is not int or attempt < 1:
                    if node == "tally" and stage.get("tallied"):
                        tallies.append(False)
                    if stage.get(field) or attempt is not None or (node == "tally" and stage.get("tallied")):
                        rows.append({"round": rnd["round"], "stage": stage_name, "node": node,
                                     "status": "unknown_attempt"})
                    continue
                key = (rnd["round"], stage_name, node, attempt)
                expected = parents.get(key, {})
                saved = stage.get(field, {})
                seats = set(expected) | set(saved)
                different = sorted(int(s) for s in seats if s not in expected or s not in saved or
                                   saved[s]["raw"] != expected[s].strip())
                if key in conflicts:
                    status = "conflicting_inputs"
                elif key not in parents:
                    status = "missing_trace"
                elif not saved:
                    status = "unrecorded"
                elif different:
                    status = "mismatch"
                else:
                    status = "matched"
                row = {"round": rnd["round"], "stage": stage_name, "node": node, "attempt": attempt,
                       "status": status, "precheck_observed": key in prechecks}
                if status in ("matched", "mismatch"):
                    row.update(matched_seats=len(seats) - len(different), different_seats=different)
                    if node == "collect" and different and state.get("words") and state.get("seats"):
                        row["changed_speeches"] = changed_speeches(state, expected, saved, different)
                    if node == "tally":
                        outcomes = vote_outcomes(state, rnd, stage, expected)
                        if outcomes is not None:
                            row["vote_outcomes"] = outcomes
                if node == "tally" and stage.get("tallied"):
                    if surviving is not None and set(rnd.get("order", [])) != surviving:
                        row["unexpected_voters"] = True
                    tallies.append(not row.get("unexpected_voters") and
                                   row.get("vote_outcomes", {}).get("tally_matches") is True)
                rows.append(row)
        # Only remove the final eliminated player. A second tie leaves all voters alive.
        if surviving is not None:
            surviving.discard(rnd.get("eliminated"))
    checked = all(tallies) if tallies else None
    return {"referee_phase": state["phase"], "nodes": rows, "all_observed_tallies_match": checked,
            "all_rendered_inputs_match": bool(rows) and all(r["status"] == "matched" for r in rows)}


def trace_events(directory):
    if not directory.is_dir():
        raise ValueError("OpenClaw sessions directory was not found")
    for path in directory.glob("*.trajectory.jsonl"):
        with path.open(encoding="utf-8") as source:
            for line in source:
                if '"context.compiled"' in line or '"model.completed"' in line:
                    yield json.loads(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path, help="Original referee undercover-game/<session>.json")
    parser.add_argument("--sessions", type=Path, help="OpenClaw directory containing *.trajectory.jsonl")
    args = parser.parse_args()
    sessions = args.sessions or args.state.parent.parent / "agents" / "main" / "sessions"
    try:
        result = audit(json.loads(args.state.read_text(encoding="utf-8")), trace_events(sessions))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(2, "Could not read the original game state and OpenClaw trajectories.\n")
    print(json.dumps(result, indent=2))
    return 0 if result["all_rendered_inputs_match"] and result["all_observed_tallies_match"] is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
