"""Settle an owner-authorized Bot loop through the normal draft queue."""

from agentclaw.community.core.evolution_runs.protocols import RunConflict
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

from .delivery import deliver
from .objects import require
from .protocols import Actor, Failure, Rejected
from .review import review
from .rounds import controls, is_loop
from .selection import selection
from .submissions import candidate_id


def requested(spec):
    api = spec.get("api") or {}
    exp = spec.get("bot_experience") or {}
    return (
        exp.get("draft_only") is True
        and api.get("mode") == "strategy_and_eval"
        and not api.get("parent_run_id")
        and api.get("owner")
        == exp.get("actor_id")
        == exp.get("owner_id")
        == spec.get("operator")
        and api.get("bot_policy", {})
        .get("delivery", {})
        .get("auto_apply_best_to_draft")
        is True
        and api.get("request", {}).get("delivery", {}).get("auto_apply_best_to_draft")
        is True
    )


def settle(service, row):
    """Re-read durable authorization. An index entry alone grants no rights."""
    api = row["payload"]["spec"]["api"]
    require(
        api["tenant"] == service.tenant and api["environment"] == service.environment,
        "access_denied",
        Failure.DENIED,
    )
    with avernet_tenant_scope(service.tenant):
        ctx = service.context(Actor(service.tenant, api["owner"]))
        with service.write_lock(ctx):
            _settle_locked(ctx, row["id"])


def _settle_locked(ctx, rid):
    key = "auto-draft/" + rid
    if ctx.objects.read(key, True):
        return
    try:
        final = ctx.row(rid)
        p = final["payload"]
        if (
            final["state"] != "completed"
            or not requested(p["spec"])
            or p.get("next_round_run_id")
        ):
            return
        status = _apply(ctx, final)
    except PermissionError:
        status = {"status": "held", "reason": "access_denied"}
    except RunConflict as exc:
        raise Rejected(Failure.UNAVAILABLE, "run_conflict") from exc
    except Rejected as exc:
        if exc.failure is Failure.UNAVAILABLE or exc.code in (
            "run_conflict",
            "write_busy",
        ):
            raise
        status = {"status": "held", "reason": exc.code}
    try:
        ctx.objects.write(key, status, immutable=True)
    except ValueError:
        # If an expired lock raced with another worker, keep the first decision.
        if not ctx.objects.read(key, True):
            raise


def _apply(ctx, final):
    p = final["payload"]
    winner = final
    if is_loop(p) or controls(p):
        choice = selection(final, ctx.row)
        best = choice.get("best_candidate") or {}
        if controls(p):
            decision = choice.get("delivery_decision") or {}
            if not decision.get("eligible"):
                return {
                    "status": "held",
                    "reason": decision.get("reason", "incomplete_chain"),
                }
        elif p.get("loop_status") not in (
            "stopped:max_rounds_reached",
            "stopped:all_passed",
        ):
            return {"status": "held", "reason": "no_eligible_winner"}
        if not choice.get("selection_final") or best.get("gate") != "PASS":
            return {"status": "held", "reason": "no_eligible_winner"}
        winner = ctx.row(best["run_id"])
    item = winner["payload"]
    if not requested(item["spec"]) or (item.get("gate") or {}).get("verdict") != "PASS":
        return {"status": "held", "reason": "no_eligible_winner"}
    rid = winner["id"]
    reason = "Automatic draft delivery for completed Bot run " + final["id"]
    if controls(p):
        reason += f" (round {best['round']}, {decision['reason']})"

    def cancelled():
        return any(
            ctx.registry.read(f"rsi/runs/{run}/cancel.json") is not None
            for run in {rid, final["id"]}
        )

    if cancelled():
        return {"status": "held", "reason": "cancelled"}
    previous = item.get("review")
    if previous and previous.get("reason") != reason:
        return {"status": "held", "reason": "already_reviewed"}
    if not previous:
        review(
            ctx,
            winner,
            {
                "candidate_id": candidate_id(winner),
                "evaluation_id": rid,
                "decision": "approve",
                "reason": reason,
            },
        )
    winner = ctx.row(rid)
    job = winner["payload"].get("delivery")
    if not job or job["status"] == "queued":
        if cancelled():
            return {"status": "held", "reason": "cancelled"}
        job = deliver(ctx, winner, "apply", seed="auto-draft-" + final["id"])
    return {"status": "submitted", "winner_run_id": rid}
