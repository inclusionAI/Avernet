"""Compare BCN parents in local OpenClaw traces with the original referee's saved game."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from referee_nodes import submission
from referee_turn import SESSION, delivery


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
        if not origin or not origin.node or (origin.session, origin.recipient) != (session, referee):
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


def audit(state, events):
    session, referee = state["session_id"], state["referee_uuid"]
    if not isinstance(session, str) or not SESSION.fullmatch(session) or not isinstance(referee, str) or not referee:
        raise ValueError("Invalid original referee session or identity")
    parents, conflicts, prechecks = observed_inputs(events, session, referee)
    rows = []
    for rnd in state["rounds"]:
        for stage_name, stage in (("regular", rnd), ("pk", rnd.get("pk") or {})):
            for kind, node, field in (("speak", "collect", "speeches"), ("vote", "tally", "votes")):
                # A retry increments the original judge's render count. Older attempts
                # cannot certify the current saved stage, even if their inputs match.
                attempt = stage.get("renders", {}).get(kind)
                if type(attempt) is not int or attempt < 1:
                    if stage.get(field) or attempt is not None:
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
                rows.append(row)
    return {"referee_phase": state["phase"], "nodes": rows,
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
    return 0 if result["all_rendered_inputs_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
