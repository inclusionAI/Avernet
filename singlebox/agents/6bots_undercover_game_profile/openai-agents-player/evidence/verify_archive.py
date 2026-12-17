"""Replay the published, redacted handoffs. Records are observations, not signed BCS events."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import runpy

HERE = Path(__file__).resolve().parent
REFEREE = HERE.parents[1] / "referee/skills/undercover-game-referee/scripts/undercover.py"
BALLOT = runpy.run_path(str(HERE.parent / "ballot.py"))
DECISIONS = BALLOT["DECISIONS"]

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


def sdk_turn(flow, seat, living, speakers, pk, parse, stats):
    kind = flow["kind"]
    sdk = flow.get("sdk")
    assigned = seat in (speakers if kind == "speak" else living)
    require(bool(sdk) == assigned, "Missing or extraneous SDK turn")
    if not assigned:
        return
    events = sdk["events"]
    prefix = f"smnode-{flow['run']}-{kind}_{seat}-"
    require(sdk["delivery"] == prefix + "0" and type(sdk["elapsed_ms"]) is int and sdk["elapsed_ms"] >= 0
            and events[0] == "accepted" and events[-1] == "final"
            and not set(events[1:-1]) & {"accepted", "final", "error", "aborted"}, "Invalid delivery order")
    decisions = [e for e in events if e in DECISIONS]
    if kind == "speak":
        require(not decisions and "cited_seat" not in sdk, "Speech attributed to a ballot decision")
        violation = sdk["source_violation"]
        require(type(violation) is bool and (violation or flow["lengths"][str(seat)][0] <= 25)
                and (seat in flow["changed"] or violation == (seat in flow["violations"])),
                "Speech ruling differs from the source")
        stats["speeches"] += 1
        stats["source_violations"] += int(sdk["source_violation"])
        stats["speech_violations"] += int(seat in flow["violations"])
        stats["pk_speeches"] += int(pk)
        return
    require(len(decisions) == 1, "Missing or repeated ballot decision")
    state = ballot_state(living, speakers, pk)
    target, note = parse(state, seat, sdk["ballot"])
    original, archived = (flow[k][str(seat)] for k in ("original", "counted"))
    require(original == archived and
            ((original == "abstain" and note == "弃权" and sdk["ballot"] == "我弃权") or
             (type(original) is int and original == target and note is None and sdk["ballot"] == f"我投{target}号")),
            "Player ballot differs from the recorded decision")
    choice = decisions[0]
    eligible = set(speakers) - {seat}
    # These canonical SDK ballots are shorter than the referee's overflow
    # exception. A violation on unchanged text cannot yield a counted vote.
    require(seat in flow["changed"] or seat not in flow["violations"], "Contradictory SDK vote ruling")
    require(("cited_seat" in sdk) == (choice == "vote_evidence"), "Unexpected or missing citation")
    if choice == "vote_evidence":
        require(target in eligible and type(sdk["cited_seat"]) is int and sdk["cited_seat"] == target
                and (not pk or len(eligible) > 1),
                "Wrong cited seat or forced PK attributed to a free choice")
        stats["pk_cited_votes"] += int(pk)
    elif choice == "fallback_regular_draw":
        require(not pk and target in eligible and "refs" not in sdk and "basis" not in sdk,
                "Invalid or misattributed regular draw")
    elif choice == "fallback_abstain":
        require(not pk and original == "abstain", "PK abstention")
    else:
        require(pk and target in eligible and (choice == "forced_pk_vote") == (len(eligible) == 1),
                "PK decision does not match the legal candidates")
    stats[choice] += 1
    stats["valid_votes" if target else "abstentions"] += 1
    stats["pk_votes"] += int(pk)


def replay(table, seen, parse):
    sid, seat, receipt = table["session"], table["seat"], table["result"]
    require(type(table["sdk_strict"]) is bool and receipt["winner"] in ("civilian", "undercover")
            and table["announced"] is True and type(seat) is int and 1 <= seat <= 6
            and table["starts"] == 1 and table["recovery"] == 0 and table["restored"] is True
            and table["checks"] > 0 and table["reread"] is True and receipt["session_suffix"] == sid
            and receipt["bcs_status"] == table["bcs"] == "completed"
            and receipt["referee_phase"] == table["phase"] == "FINISHED"
            and receipt["result_verified"] is True and receipt["status"] == "verified"
            and re.fullmatch("[a-f0-9]{64}", receipt["result_sha256"]), f"{sid}: incomplete result")
    living = speakers = list(range(1, 7))
    stats = Counter()
    # All final attachments were checked against the tally. Later samples also
    # captured the actual revealed state, independently of the attachment.
    spy = receipt["published_undercover"]
    require(type(spy) is int and spy in living, "Invalid published role")
    if "revealed" in table:
        roles = table["revealed"]
        require(roles["max_rounds"] == 6 and roles["undercover"] == [spy]
                and seat_list(roles["undercover"], living), "Expected the default six-seat configuration")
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
        different = set(flow["changed"])
        require(set(flow["wrapped"]) <= different, f"{rid}: wrapper without text change")
        stats["nodes"] += len(nodes)
        stats["wrapped"] += len(flow["wrapped"])
        stats["changed"] += len(different)
        stats["sdk_changed"] += int(seat in different)
        stats["handoffs"] += len(seats)
        if "sha256" in flow:
            start, end = flow["sha256"]
            require(all(re.fullmatch("[0-9a-f]{64}", digest) for digest in (start, end))
                    and (start == end) == (not different), "Text comparison and digests disagree")
        traced = (set(flow["parents_verified"]) & set(flow["archive_verified"])) if flow["args"] == 1 else set()
        stats["traced"] += len(traced)
        stats["sdk_traced"] += int(seat in traced)
        sdk_turn(flow, seat, living, speakers, pk, parse, stats)
        if "public" in flow:
            public_text(sid, flow, seats, speakers, pk, parse)
            stats["public_turns"] += len(seats)
            if kind == "vote" and seat in seats:
                require(flow["sdk"]["ballot"] == flow["public"][str(seat)], "Different SDK ballot text")
        if kind == "speak":
            require(set(flow["lengths"]) == set(map(str, speakers)), "Missing speech length")
            bold = flow.get("dropped_outer_bold", [])
            require(seat_list(bold, different), "Removed bold must remain a recorded change")
            stats["dropped_outer_bold"] += len(bold)
            for s in speakers:
                source, saved = flow["lengths"][str(s)]
                require(source > 0 and saved > 0 and (s in different or source == saved)
                        and (s not in bold or source == saved + 4)
                        and (saved <= 25 or s in flow["violations"]), "Inconsistent speech length or ruling")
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
            stats["tied_pk"] += 1
            stats["natural_pk"] += int(not different and traced == set(living)
                                       and not any(v == "invalid" for v in flow["original"].values()))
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
    require(set(table["actions"]) == ACTIONS
            and all(type(value) is int and stats[k] == value for k, value in table["actions"].items())
            and (not table["sdk_strict"] or not stats["sdk_changed"]), "SDK totals or strict mismatch")
    stats["sdk_strict"] = int(table["sdk_strict"])
    stats["outcome_replayed"] = 1
    stats["all_verbatim"] = int(not stats["changed"] and stats["traced"] == stats["handoffs"])
    stats["finished"] = 1
    return stats


def _continuous(series, earlier, version, sessions, expected, *, hints=True):
    """Reconcile consecutive games without reusing a graph from another batch."""
    require(series["version"] == version
            and series["model"] == "Spark-X2.6" and series["stock_referee"] is True
            and series["human"] == "automated" and type(series["deployments"]) is int
            and series["deployments"] == 1 and len(series["tables"]) == len(sessions),
            "Wrong continuous-play setup")
    seen = {f["run"] for group in earlier for table in group["tables"]
            for f in table.get("flows", table.get("graphs", []))}
    parse = runpy.run_path(str(REFEREE))["parse_vote"]
    counts = Counter()
    last = 0
    for i, (table, sid) in enumerate(zip(series["tables"], sessions), 1):
        require(table["session"] == sid and table["attempt"] == i and table["start_ms"] > last
                and table["format_hints"] == (["speak", "vote"] if hints else []) and table.get("revealed")
                and all("sha256" in f for f in table["flows"]), "Wrong session or missing handoff")
        counts.update(replay(table, seen, parse))
        last = table["flows"][-1]["time"]
    for name, total in expected.items():
        require(counts[name] == total, f"Continuous play: unexpected {name}")
    return counts


TRIPLE_DIGEST = "308dd5eac716c4521023c704c38ea3c879893b234610b63976f9aaf97eb63a57"
VOTE_BUILDS = json.loads((HERE / "vote-builds.json").read_text(encoding="utf-8"))
OPENING_BUILDS = {b["version"] for b in VOTE_BUILDS if b["opening"]}


def verify_triple(series):
    """Recreate the six decisions from the public history available at each vote."""
    counts = _continuous(series, [], "9842616df4926c7b56a95d7c323f9dd7b1e710d7",
                         ("e74df414", "3da67042", "0c6c6029"),
                         dict(finished=3, sdk_strict=3, all_verbatim=3, nodes=85, traced=67, handoffs=67,
                              public_turns=67, speeches=6, speech_violations=0, valid_votes=6, vote_evidence=6,
                              natural_pk=1, pk_speeches=1, pk_votes=1, pk_cited_votes=1))
    verify_citations(series, TRIPLE_DIGEST)
    return counts


def public_ballots(series):
    """Yield each SDK vote with a snapshot of only the speeches available then."""
    for table in series["tables"]:
        prior = []
        for flow in table["flows"]:
            if flow["kind"] == "speak":
                # Clue identifiers follow speaking order, not JSON object key order.
                lines = [{"seat": int(s), "text": v} for s, v in sorted(flow["public"].items())]
                prior.append(dict(speeches=lines, round=flow["round"], stage=flow["stage"]))
            elif flow.get("sdk"):
                choices = tuple(s for s in flow["order"] if s != table["seat"])
                yield table, flow, choices, prior.copy()


def verify_citations(series, expected_digest):
    """Replay only the published evidence available before each ballot."""
    engine = BALLOT
    for table, flow, choices, prior in public_ballots(series):
        sdk = flow["sdk"]
        if "fallback_regular_draw" in sdk["events"]:
            pool = engine["regular_draw_pool"](engine["public_clues"](prior), choices)
            require(sdk["ballot"] in {f"我投{s}号" for s in pool}, "Draw outside the public slate")
        if "vote_evidence" not in sdk["events"]:
            continue
        lead, *context = sdk["refs"]
        draft = json.dumps(dict(lead=lead, context=context[0] if context else None))
        clues = engine["public_clues"](prior)
        if series["version"] in OPENING_BUILDS and flow["stage"] == "regular":
            clues = engine["opening_clues"](clues, choices, flow["round"]) or clues
        decision = engine["resolve_ballot"](draft, choices, clues)
        require(decision == (sdk["cited_seat"], sdk["basis"], sdk["refs"]), "Wrong public citation")
    verify_snapshot(series, expected_digest)


def verify_snapshot(series, expected_digest):
    # Pin exact observations too, including equivalent changes to both sides of a handoff.
    raw = json.dumps(series, sort_keys=True, separators=(",", ":")).encode()
    require(hashlib.sha256(raw).hexdigest() == expected_digest,
            "Published continuous games changed")


def verify_vote_games(batches, earlier):
    """Count a civilian hit only when the spy is among this vote's eligible seats."""
    outputs = []
    for series, build in zip(batches, VOTE_BUILDS, strict=True):
        counts = _continuous(series, [*earlier, *batches[:len(outputs)]], build["version"],
                             build["sessions"], {}, hints=build["format_hints"])
        verify_citations(series, build["sha256"])
        for table in series["tables"]:
            spy = table["result"]["published_undercover"]
            for flow in table["flows"]:
                if flow["kind"] != "vote" or "sdk" not in flow:
                    continue
                if table["seat"] == spy:
                    counts["spy_votes"] += 1
                elif spy not in flow["order"]:
                    counts["unavailable"] += 1
                else:
                    counts["eligible"] += 1
                    counts["hits"] += int(flow["counted"][str(table["seat"])] == spy)
                    counts["cited_hits"] += int(flow["sdk"].get("cited_seat") == spy)
        outputs.append(counts)
    return outputs


def render_spectator(html, batches):
    """Refresh the offline viewer from checked public fields only."""
    public_clues = BALLOT["public_clues"]
    games = []
    for series in batches:
        for table in reversed(series["tables"]):
            result = table["result"]
            winner = "平民" if result["winner"] == "civilian" else "卧底"
            turns = []
            flows = table["flows"]
            next_ref = 1
            for speech, vote in zip(flows[::2], flows[1::2], strict=True):
                # A fully masked line remains visible but does not consume an E number.
                lines = dict(sorted(speech["public"].items()))
                clues = public_clues([{"speeches": lines}])
                refs = {c.seat: f"E{i}" for i, c in enumerate(clues.values(), next_ref)}
                next_ref += len(refs)
                turns.append(dict(
                    round=speech["round"], stage=speech["stage"],
                    speeches=[[int(s), text, refs.get(int(s))] for s, text in lines.items()],
                    ballots=[[int(s), 0 if v == "abstain" else v] for s, v in vote["counted"].items()],
                    out=None if vote["tie"] else vote["eliminated"], tied=vote["tie"],
                    refs=vote.get("sdk", {}).get("refs")))
            games.append(dict(source=table["session"], build=series["version"][:8], worker=table["seat"],
                              result=f"原桌{winner}获胜。", undercover=result["published_undercover"], rounds=turns))
    opening = '<script type="application/json" id="matches">'
    require(html.count(opening) == 1, "Expected one spectator data block")
    before, tail = html.split(opening)
    _, closing, after = tail.partition("</script>")
    require(closing, "Unclosed spectator data block")
    lines = [json.dumps(game, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c") for game in games]
    return before + opening + "[\n    " + ",\n    ".join(lines) + "\n  ]" + closing + after


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-spectator", action="store_true", help="Update spectator.html after verification")
    args = parser.parse_args()
    triple = json.loads((HERE / "stock-dec15.json").read_text(encoding="utf-8"))
    print(triple["version"][:8], "continuous", json.dumps(verify_triple(triple), sort_keys=True))
    batches = json.loads((HERE / "stock-votes.json").read_text(encoding="utf-8"))
    for group, counts in zip(batches, verify_vote_games(batches, [triple])):
        print(group["version"][:8], "voting", json.dumps(counts, sort_keys=True))
    if args.refresh_spectator:
        viewer = HERE.parent / "spectator.html"
        updated = render_spectator(viewer.read_text(encoding="utf-8"), [triple, *batches])
        viewer.write_text(updated, encoding="utf-8", newline="\n")
    for table in triple["tables"]:
        for flow in table["flows"]:
            if flow["kind"] == "vote":
                print(table["session"], flow["round"], flow["stage"], flow["counts"],
                      flow["sdk"]["ballot"], flow["sdk"]["refs"], "out", flow["eliminated"])
