"""Replay the published, redacted handoffs. Records are observations, not signed BCS events."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from evidence.check_result import REFEREE, vote_source

ACTIONS = {"speeches", "speech_violations", "valid_votes", "abstentions", "invalid_votes"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def seat_list(values, allowed):
    return (isinstance(values, list) and all(type(s) is int and s in allowed for s in values)
            and len(values) == len(set(values)))


def leaders(votes, living, candidates, pk):
    """Recount the six-seat table, treating a zero-vote tie as no PK."""
    require(set(votes) == set(map(str, living)), "Incomplete or extra seat in the tally")
    counts = Counter()
    for seat, target in votes.items():
        if target == "invalid" or (not pk and target == "abstain"):
            continue
        require(type(target) is int and target in candidates and target != int(seat), "Illegal vote")
        counts[str(target)] += 1
    highest = max(counts.values(), default=0)
    return sorted(int(s) for s, count in counts.items() if count == highest), dict(counts)


def ballot_state(living, speakers, pk):
    return {"seats": [{"seat": s, "alive": True, "kind": "bot", "bot_uuid": f"seat-{s}",
                       "display": f"{s}号"} for s in living],
            "rounds": [{"pk": {"order": speakers}} if pk else {}]}


def public_text(sid, flow, seats, speakers, pk, parse):
    """Rebuild both observed digests from public turns of a completed game."""
    lines = flow["public"]
    require(set(lines) == set(map(str, seats)) and all(isinstance(v, str) and v for v in lines.values()),
            "Missing public turn")
    raw = json.dumps([sid, flow["run"], lines], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    require(flow["sha256"] == [hashlib.sha256(raw.encode()).hexdigest()] * 2, "Public text differs from handoff")
    if flow["kind"] == "speak":
        require(flow["lengths"] == {s: [len(v), len(v)] for s, v in lines.items()}, "Wrong speech lengths")
        return
    state = ballot_state(seats, speakers, pk)
    for s, text in lines.items():
        target, note = parse(state, int(s), text)
        value = target if target else ("abstain" if note == "弃权" else "invalid")
        require(value == flow["original"][s], "Public ballot differs from the referee target")


def sdk_turn(flow, seat, choices, pk, history, stats):
    sdk = flow["sdk"]
    events = sdk["events"]
    name = f"smnode-{flow['run']}-{flow['kind']}_{seat}-0"
    require(sdk["delivery"] == name and type(sdk["elapsed_ms"]) is int and sdk["elapsed_ms"] >= 0,
            "Invalid delivery")
    if flow["kind"] == "speak":
        text = flow["public"][str(seat)]
        require(events == ["accepted", "final"] and sdk["source_violation"] == (seat in flow["violations"])
                and hashlib.sha256(text.encode()).hexdigest() == sdk["speech_sha256"],
                "Speech ruling differs from the source")
        stats["speeches"] += 1
        stats["speech_violations"] += int(sdk["source_violation"])
        stats["pk_speeches"] += int(pk)
        return
    # This batch recorded only cited ballots. Reuse the live audit against history so far.
    target = flow["counted"][str(seat)]
    retry = "pk_reference_retry" if pk else "regular_reference_retry"
    require(type(target) is int and target in choices and sdk["ballot"] == f"我投{target}号"
            and flow["public"][str(seat)] == sdk["ballot"] and seat not in flow["violations"]
            and events[:1] == ["accepted"] and events[-2:] == ["vote_evidence", "final"]
            and events[1:-2] in ([], ["draft_rejected"], ["draft_rejected", "draft_rejected", retry])
            and not (pk and len(choices) == 1), "Missing or inconsistent cited vote")
    action = dict(event="vote_evidence", seat=sdk["cited_seat"], refs=sdk["refs"], basis=sdk["basis"])
    vote_source(action, {"round": flow["round"], "history": history}, choices, target, pk)
    stats["valid_votes"] += 1
    stats["pk_votes"] += int(pk)


def replay(table, seen, parse):
    sid, seat, receipt = table["session"], table["seat"], table["result"]
    require(table["sdk_strict"] is True and receipt["winner"] in ("civilian", "undercover")
            and table["announced"] is True and type(seat) is int and 1 <= seat <= 6
            and table["starts"] == 1 and table["recovery"] == 0 and table["restored"] is True
            and table["checks"] > 0 and table["reread"] is True and receipt["session_suffix"] == sid
            and receipt["bcs_status"] == table["bcs"] == "completed"
            and receipt["referee_phase"] == table["phase"] == "FINISHED"
            and receipt["result_verified"] is True and receipt["status"] == "verified"
            and re.fullmatch("[a-f0-9]{64}", receipt["result_sha256"]), f"{sid}: incomplete result")
    living = speakers = list(range(1, 7))
    stats = Counter()
    history = []
    spy = receipt["published_undercover"]
    roles = table["revealed"]
    require(roles["max_rounds"] == 6 and roles["undercover"] == [spy] and type(spy) is int and spy in living,
            "Expected the default six-seat configuration")
    winner = regular_elimination = None
    previous, rnd, pk, kind = table["start_ms"], 1, False, "speak"
    for flow in table["flows"]:
        rid = flow["run"]
        require(winner is None and rid not in seen and re.fullmatch("sm-[a-f0-9-]{36}", rid) and previous <= flow["time"]
                and (flow["kind"], flow["round"], flow["stage"]) == (kind, rnd, "pk" if pk else "regular"),
                f"{sid}: invalid workflow or PK sequence")
        previous = flow["time"]
        seen.add(rid)
        seats = speakers if kind == "speak" else living
        nodes = ["collect"] if kind == "speak" else ["vote_start", "tally"]
        nodes += [f"{kind}_{s}" for s in seats]
        require(flow["done"] is True and flow["completed"] == len(nodes) and sorted(flow["nodes"]) == sorted(nodes)
                and flow["render"] == 1, f"{rid}: wrong seats or incomplete workflow")
        for key in ("changed", "wrapped", "violations", "parents_verified", "archive_verified"):
            require(seat_list(flow[key], seats), f"{rid}: invalid {key} seats")
        require(not flow["changed"] and not flow["wrapped"], "Saved text changed")
        public_text(sid, flow, seats, speakers, pk, parse)
        stats["nodes"] += len(nodes)
        stats["handoffs"] += len(seats)
        traced = set(flow["parents_verified"]) & set(flow["archive_verified"]) if flow["args"] == 1 else set()
        stats["traced"] += len(traced)
        require(("sdk" in flow) == (seat in seats), "Missing or extraneous SDK turn")
        if seat in seats:
            choices = tuple(s for s in speakers if s != seat)
            sdk_turn(flow, seat, choices, pk, history, stats)
            if kind == "vote" and seat != spy and spy in choices:
                stats["eligible"] += 1
                stats["hits"] += int(flow["counted"][str(seat)] == spy)
        if kind == "speak":
            lines = [{"seat": s, "text": flow["public"][str(s)]} for s in speakers]
            require(all(len(line["text"]) <= 25 or line["seat"] in flow["violations"] for line in lines),
                    "Overlength speech without a violation")
            history.append({"round": rnd, "stage": flow["stage"], "speeches": lines})
            kind = "vote"
            continue
        require(seat_list(flow["parsed"], living) and flow["parsed"] == living and flow["pending"] is False,
                "Incomplete referee decisions")
        require(seat_list(flow["order"], speakers) and flow["order"] == speakers,
                "Referee candidates differ from expected speakers")
        original, before = leaders(flow["original"], living, speakers, pk)
        counted, after = leaders(flow["counted"], living, speakers, pk)
        require(flow["tie"] is (len(counted) != 1) and all(type(v) is int for v in flow["counts"].values())
                and after == flow["counts"] and before == after and original == counted
                and flow["original"] == flow["counted"], "Natural count differs from the actual tally")
        kind = "speak"
        require(flow["eliminated"] is None or type(flow["eliminated"]) is int, "Invalid elimination")
        if not pk and len(counted) > 1:
            # The referee later copies the PK elimination back to the regular round.
            pk, speakers = True, counted
            regular_elimination = flow["eliminated"]
            stats["natural_pk"] += int(traced == set(living) and "invalid" not in flow["original"].values())
            continue
        eliminated = counted[0] if len(counted) == 1 else None
        require(flow["eliminated"] == eliminated and (not pk or regular_elimination == eliminated),
                "Elimination differs from tally or regular round backfill")
        if eliminated:
            living.remove(eliminated)
        if spy not in living:
            winner = "civilian"
        elif len(living) <= 2 or rnd >= 6:
            winner = "undercover"
        pk, speakers, rnd = False, living, rnd + 1
    require(winner == receipt["winner"], "Inconsistent winning side or premature termination")
    require(kind == "speak" and not pk and rnd > 1 and rnd - 1 == receipt["round"], "Incomplete round")
    totals = table["actions"]
    require(set(totals) == ACTIONS and all(type(v) is int and stats[k] == v for k, v in totals.items()),
            "SDK totals disagree")
    stats["finished"] = 1
    return stats


def verify(series):
    require(series["stock_referee"] is True and series["human"] == "automated"
            and series["deployments"] == 1 and len(series["tables"]) == 3, "Wrong deployment")
    parse = runpy.run_path(str(REFEREE))["parse_vote"]
    counts, seen, last = Counter(), set(), 0
    for i, table in enumerate(series["tables"], 1):
        require(table["attempt"] == i and table["start_ms"] > last and table["format_hints"] == [],
                "Expected consecutive stock games without extra hints")
        counts.update(replay(table, seen, parse))
        last = table["flows"][-1]["time"]
    raw = json.dumps(series, sort_keys=True, separators=(",", ":")).encode()
    require(hashlib.sha256(raw).hexdigest() == 'b38fc69f55c2cce46c55d14c624acd90d35ddd9ed97b2cbf8abd8513408ea4f6',
            "Unexpected change to the archived observations")
    return counts


if __name__ == "__main__":
    data = json.loads((HERE / "stock-games.json").read_text(encoding="utf-8"))
    print(json.dumps(verify(data), sort_keys=True))
