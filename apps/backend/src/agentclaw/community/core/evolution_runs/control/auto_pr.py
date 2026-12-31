"""Resume the handoff from durable human approval to the existing PR worker."""

from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

from .delivery import deliver
from .objects import Objects, digest, encode, now, require, segment
from .protocols import Actor, Failure, Rejected


def prefix(environment, tenant):
    return "rsi/pr-pending/" + digest(encode([environment, tenant])) + "/"


def requested(row):
    spec = row["payload"]["spec"]
    api = spec.get("api") or {}
    return (
        api.get("create_pr_after_approval") is True
        and api.get("mode") == "strategy_and_eval"
        and not api.get("parent_run_id")
        and not spec.get("bot_experience")
        and not api.get("scoring")
    )


def track(ctx, row):
    # Before the SQL decision, under the same owner lock as recovery. This
    # marker is an index, never authorization to push a patch.
    require(ctx.cfg.pr_delivery, "pr_worker_unavailable", Failure.UNAVAILABLE)
    ctx.registry.create(
        prefix(ctx.environment, ctx.actor.tenant) + segment(row["id"]), b"1"
    )


def enqueue(ctx, row):
    require(not ctx.bot_only and requested(row), "access_denied", Failure.DENIED)
    review = row["payload"].get("review") or {}
    require(
        review.get("evaluation_id") == row["id"], "approval_not_ready", Failure.CONFLICT
    )
    # Reuse the manual path's live evidence, winner and patch checks, and
    # deterministic job id for a lost response or concurrent reconciliation.
    return deliver(ctx, row, "create_pr")


def _blocked(objects, rid, reason):
    return objects.write(
        "deliveries/" + rid,
        {"status": "blocked", "reason": reason, "at": now()},
        immutable=True,
    )


def _settle(ctx, current):
    rid = current["id"]
    prior = ctx.objects.read("deliveries/" + rid, True)
    if prior:
        return prior
    try:
        return enqueue(ctx, current)
    except Rejected as exc:
        if exc.failure is Failure.UNAVAILABLE or exc.code in (
            "run_conflict",
            "write_busy",
        ):
            raise
        return _blocked(ctx.objects, rid, exc.code)
    except PermissionError:
        return _blocked(ctx.objects, rid, "access_denied")


def after_approval(ctx, rid):
    # The journal and recovery marker have committed. A failed registry
    # read/create must not turn the durable approval into a failed request.
    try:
        return _settle(ctx, ctx.row(rid))
    except (OSError, RuntimeError, ValueError, Rejected):
        return {"status": "pending"}


def recover(service, row, acknowledge):
    api = row["payload"]["spec"]["api"]
    require(
        api["tenant"] == service.tenant and api["environment"] == service.environment,
        "access_denied",
        Failure.DENIED,
    )
    require(service.cfg.enabled, "control_unavailable", Failure.UNAVAILABLE)
    with avernet_tenant_scope(service.tenant):
        actor = Actor(service.tenant, api["owner"])
        objects = Objects(service.runtime().registry, actor)
        with service.object_lock(objects):
            rid = segment(row["id"])
            current = service.journal().get(service.cfg.scopes["repo"], rid)
            require(current and current["id"] == rid, "run_conflict", Failure.CONFLICT)
            live = current["payload"]["spec"]["api"]
            require(
                all(live[k] == api[k] for k in ("tenant", "environment", "owner")),
                "access_denied",
                Failure.DENIED,
            )
            if (
                requested(current)
                and (current["payload"].get("review") or {}).get("decision")
                == "approve"
                and not objects.read("deliveries/" + rid, True)
            ):
                if actor.owner not in service.cfg.operators:
                    # Revoked operators can no longer open a request context.
                    # Only record the refusal, never dispatch on their behalf.
                    _blocked(objects, rid, "access_denied")
                else:
                    ctx = service.context(actor)
                    _settle(ctx, ctx.check(current))
            # Keep transient failures indexed until a durable receipt exists.
            acknowledge()
