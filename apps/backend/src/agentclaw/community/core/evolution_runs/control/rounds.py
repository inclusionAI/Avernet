"""Bounded repository and Bot loops. Only a settled, verified evaluation can create a successor."""

from .objects import require
from .protocols import RoundJournal


def is_loop(payload):
    spec = payload["spec"]
    api = spec.get("api") or {}
    return api.get("mode") == "strategy_and_eval" and spec.get("max_rounds", 1) > 1


def stop_reason(payload):
    if "bot_eval_pair" in payload:
        # A non-regression PASS may still leave questions unanswered.
        verdict = payload["gate"]["verdict"]
        if verdict not in ("PASS", "FAIL"):
            return "gate_" + verdict.lower()
        cases = payload["bot_eval_pair"]["candidate"]["cases"]
        if not cases or any(c["passed"] is None for c in cases):
            return "incomplete_evaluation"
        if all(c["passed"] for c in cases):
            return "all_passed"
        if payload["round_index"] >= payload["spec"]["max_rounds"]:
            return "max_rounds_reached"
        return None
    if "scores" not in payload:
        verdict = (payload.get("gate") or {}).get("verdict")
        if verdict != "FAIL":
            return "gate_" + (verdict or "missing").lower()
    cases = payload.get("scores", payload.get("final_cases"))
    if not cases or not any(c["candidate"] is False for c in cases):
        if cases and all(c["candidate"] is True for c in cases):
            return "all_passed"
        return "no_scored_failures"
    if payload["round_index"] >= payload["spec"]["max_rounds"]:
        return "max_rounds_reached"
    return None


def finish_round(journal, row, payload, *, store=None):
    ref = payload.get("feedback")
    require(
        ref and ref["evaluation_id"] == row["id"] and ref["sha256"],
        "missing_round_feedback",
    )
    reason = stop_reason(payload)
    # A rolling downgrade can strand a previously accepted loop. Never split
    # completion and enqueue into two unprotected journal writes.
    if not reason and not isinstance(journal, RoundJournal):
        reason = "journal_unavailable"
    if reason:
        return journal.move(
            row, "completed", payload | {"loop_status": "stopped:" + reason}
        )

    spec = payload["spec"]
    if spec.get("bot_experience"):
        payload = payload | {"phase": "completed", "recommendation": "hold"}
    api = spec["api"]
    # api.parent_run_id is reserved for evaluation-only forks, which skip strategy execution.
    next_api = api | {
        "request": api["request"] | {"feedback": {"evaluation_id": row["id"]}},
        "feedback": ref,
        "inherit_candidate": True,
    }
    child = {
        "io_mode": "mount_v1",
        "phase": "pending",
        "recover_start": True,
        "spec": spec | {"api": next_api},
        "operator": payload["operator"],
        "loop_key": payload["loop_key"],
        "loop_root_run_id": payload.get("loop_root_run_id", row["id"]),
        "round_index": payload["round_index"] + 1,
        "parent_run_id": row["id"],
        "prior_evaluation_run_id": row["id"],
    }
    # A cancel can arrive while the receiver is being verified, after the
    # worker's initial scan. Recheck immediately before committing a successor.
    if store is not None and store.read_bytes(f"rsi/runs/{row['id']}/cancel.json"):
        return journal.move(
            row,
            "cancelled",
            payload | {"phase": "cancelled", "loop_status": "stopped:cancelled"},
        )
    return journal.complete_and_enqueue(
        row,
        payload | {"loop_status": "continued_next_round"},
        child,
        spec["max_wall_clock_s"] + spec["eval_timeout_s"] + 900,
    )
