"""Bounded repository and Bot loops. A verified no-change can reuse the last evaluated input."""

from .loop_policy import frozen
from .objects import require
from .protocols import RoundJournal


def is_loop(payload):
    spec = payload["spec"]
    api = spec.get("api") or {}
    return api.get("mode") == "strategy_and_eval" and spec.get("max_rounds", 1) > 1


def controls(payload):
    policy = frozen(payload["spec"].get("api") or {})
    return policy["early_stop"] if policy else None


def stop_reason(payload):
    settings = controls(payload)
    if "bot_eval_pair" in payload or (settings and "scores" not in payload):
        # A non-regression PASS may still leave questions unanswered.
        verdict = (payload.get("gate") or {}).get("verdict")
        if verdict not in ("PASS", "FAIL"):
            return "gate_" + (verdict or "missing").lower()
        if "bot_eval_pair" in payload:
            cases = payload["bot_eval_pair"]["candidate"]["cases"]
            outcomes = [c["passed"] for c in cases]
        else:
            outcomes = [c["candidate"] for c in payload.get("final_cases", ())]
        if not outcomes or any(value is None for value in outcomes):
            return "incomplete_evaluation"
    else:
        # Pre-policy repository runs used the first paired PASS as a stop.
        if "scores" not in payload:
            verdict = (payload.get("gate") or {}).get("verdict")
            if verdict != "FAIL":
                return "gate_" + (verdict or "missing").lower()
        cases = payload.get("scores", payload.get("final_cases")) or []
        outcomes = [c["candidate"] for c in cases]
        if not outcomes or (False not in outcomes and None in outcomes):
            return "no_scored_failures"
    if all(outcomes) and (settings or {}).get("stop_on_all_passed", True):
        return "all_passed"
    if payload["round_index"] >= payload["spec"]["max_rounds"]:
        return "max_rounds_reached"
    return None


def finish_round(journal, row, payload, *, store=None):
    ref = payload.get("feedback")
    require(
        ref and ref["evaluation_id"] == row["id"] and ref["sha256"],
        "missing_round_feedback",
    )
    if controls(payload):
        payload = payload | {"consecutive_no_change": 0}
    return _finish(journal, row, payload, stop_reason(payload), ref, store)


def finish_no_change(journal, row, payload, *, store=None, disabled=False):
    count = payload.get("consecutive_no_change", 0) + 1
    payload = payload | {
        "consecutive_no_change": count,
        "phase": "completed",
        "recommendation": "hold",
    }
    reason = None
    if disabled:
        reason = "profile_disabled"
    elif count >= controls(payload)["consecutive_no_change"]:
        reason = "consecutive_no_change"
    elif payload["round_index"] >= payload["spec"]["max_rounds"]:
        reason = "max_rounds_reached"
    return _finish(journal, row, payload, reason, None, store)


def finish_unevaluated(journal, row, payload):
    """An interrupted strategy cannot extend a no-change streak or authorize delivery."""
    reason = "no_candidate"
    if payload.get("blocked_reason"):
        reason = "blocked"
    elif payload.get("candidate") or payload.get("repo_patches"):
        reason = "no_evaluation"
    return complete(
        journal,
        row,
        payload
        | {
            "phase": "completed",
            "recommendation": "hold",
            "consecutive_no_change": 0,
            "loop_status": "stopped:" + reason,
        },
    )


def complete(journal, row, payload):
    if controls(payload):
        from .selection import selection

        final = row | {"state": "completed", "payload": payload}
        # Store the audit result under the same fence as the terminal transition.
        # Review and delivery still check the live chain and permissions.
        choice = selection(final, lambda rid: journal.get(row["scope"], rid))
        payload = payload | {"loop_selection": choice}
    return journal.move(row, "completed", payload)


def _finish(journal, row, payload, reason, ref, store):
    # A rolling downgrade can strand a previously accepted loop. Never split
    # completion and enqueue into two unprotected journal writes.
    if not reason and not isinstance(journal, RoundJournal):
        reason = "journal_unavailable"
    if reason:
        return complete(journal, row, payload | {"loop_status": "stopped:" + reason})

    spec = payload["spec"]
    if spec.get("bot_experience") or controls(payload):
        payload = payload | {"phase": "completed", "recommendation": "hold"}
    api = spec["api"]
    # api.parent_run_id is reserved for evaluation-only forks, which skip strategy execution.
    # A no-change round has no evaluation artifact. Preserve the previous
    # frozen inputs, including any manually bound feedback on the first run.
    next_api = api
    if ref:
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
        "prior_evaluation_run_id": row["id"]
        if ref
        else payload.get("prior_evaluation_run_id"),
    }
    if controls(payload):
        child["consecutive_no_change"] = payload["consecutive_no_change"]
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
