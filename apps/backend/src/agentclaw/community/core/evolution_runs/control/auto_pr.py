"""Resume the handoff from durable human approval to the existing PR worker."""

from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

from .delivery import deliver
from .objects import digest, encode, require, segment
from .protocols import Actor, Failure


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


def recover(service, row, acknowledge):
    api = row["payload"]["spec"]["api"]
    require(
        api["tenant"] == service.tenant and api["environment"] == service.environment,
        "access_denied",
        Failure.DENIED,
    )
    with avernet_tenant_scope(service.tenant):
        ctx = service.context(Actor(service.tenant, api["owner"]))
        with service.write_lock(ctx):
            current = ctx.row(row["id"])
            if (
                requested(current)
                and (current["payload"].get("review") or {}).get("decision")
                == "approve"
            ):
                if not ctx.objects.read("deliveries/" + row["id"], True):
                    enqueue(ctx, current)
            # Remove the index while still fenced against a new approval.
            acknowledge()
