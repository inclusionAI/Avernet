"""Replay Xiaoman's published ballots with the stock referee. Uses only the standard library."""

from collections import Counter
import json
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
REFEREE = HERE.parents[1] / "referee/skills/undercover-game-referee/scripts/undercover.py"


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
            voter, alive = row["voter"], row["alive"]
            candidates = row.get("pk_candidates")
            if voter not in alive or len(alive) != len(set(alive)):
                raise ValueError(f"{key}: inconsistent living seats")
            if stage == "pk" and candidates and len(set(candidates)) >= 2 and set(candidates).issubset(alive):
                speakers = candidates
            elif stage == "regular" and candidates is None:
                speakers = alive
            else:
                raise ValueError(f"{key}: inconsistent stage or PK candidates")
            # Published ballots name seat numbers. Actor-ID aliases are unnecessary for these inputs.
            state = {
                "seats": [{"seat": seat, "alive": True, "kind": "bot", "bot_uuid": f"seat-{seat}"} for seat in alive],
                "rounds": [{"pk": {"order": candidates}} if stage == "pk" else {}],
            }
            target, reason = parse_vote(state, voter, row["ballot"])
            expected = (None, "弃权") if row["target"] is None else (row["target"], None)
            if (target, reason) != expected:
                raise ValueError(f"{key}: referee parsed {target!r}, {reason!r}")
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
    release = json.loads((HERE / "referee-continuation.json").read_text(encoding="utf-8"))["release"]
    turns = [json.loads(line) for line in (HERE / "free-table-turns.jsonl").read_text(encoding="utf-8").splitlines()]
    counts = verify(release["sessions"], turns, runpy.run_path(str(REFEREE))["parse_vote"])
    print(f"{len(release['sessions'])} games, {len(turns)} ballots: {counts['valid_votes']} votes, "
          f"{counts['abstentions']} explicit abstentions, {counts['speeches']} public speeches, "
          f"{counts['speech_violations']} recorded speech violations.")
