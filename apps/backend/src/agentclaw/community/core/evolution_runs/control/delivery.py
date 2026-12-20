"""Only owner-approved, paired, immutable candidates may cross this boundary."""

import asyncio

from agentclaw.community.core.bot_genome.errors import (
    Drifted,
    NotPromotable,
    RefConflict,
)
from agentclaw.community.core.bot_genome.promotion.promotion_service_protocol import (
    ManualPromotionAuthorization,
)
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)

from .objects import digest, encode, now, require, segment
from .protocols import Failure, Rejected
from .review import review_evidence
from .submissions import candidate_id


def deliver(ctx, row, op):
    p = row["payload"]
    review = p.get("review") or {}
    require(
        review.get("decision") == "approve"
        and review["operator"] == ctx.actor.owner
        and review["candidate_id"] == candidate_id(row),
        "approval_required",
        Failure.CONFLICT,
    )
    evaluated = ctx.row(review["evaluation_id"])
    data = evaluated["payload"]
    spec = data["spec"]

    require(
        review_evidence(ctx, row, evaluated) == review.get("evidence_sha256"),
        "approval_stale",
        Failure.CONFLICT,
    )
    is_bot = bool(spec.get("bot_experience"))
    require((op == "apply") == is_bot, "target_mismatch")
    record = "deliveries/" + row["id"]
    prior = ctx.objects.read(record, True)
    if prior:
        return prior
    auth_id = digest(encode([row["id"], review]))[:32]
    if is_bot:
        bot = ctx.resolve_bot(BotExperienceSnapshotSpec(**spec["bot_experience"]))
        require(bot.owner_id == ctx.actor.owner, "owner_required", Failure.DENIED)
        registry = ctx.bots.registry.get()
        rev = registry.get_revision(bot, data["candidate_revision"]).revision
        require(
            rev.parent
            == data["parent_revision"]
            == spec["bot_experience"]["revision_ref"],
            "target_changed",
            Failure.CONFLICT,
        )
        auth = ManualPromotionAuthorization(
            id=auth_id,
            candidate_id=rev.patch_digest,
            run_id=evaluated["id"],
            revision_id=rev.id,
            parent_revision_id=rev.parent,
            strategy=spec["strategy_ref"],
            user_id=ctx.actor.owner,
            reason=review["reason"],
            authorized_at=review["at"],
        )
        try:
            promotion = asyncio.run(ctx.promotion().promote_manual(bot, auth))
        except (Drifted, NotPromotable, RefConflict) as exc:
            raise Rejected(Failure.CONFLICT, "target_changed") from exc
        receipt = {
            "status": promotion.status.value,
            "promotion_id": promotion.id,
            "revision": promotion.revision,
            "rollback_revision": promotion.from_revision,
        }
    else:
        require(ctx.cfg.pr_delivery, "pr_worker_unavailable", Failure.UNAVAILABLE)
        (patch,) = p["repo_patches"]
        require(
            patch["repo"] == ctx.cfg.repository
            and patch["bundle_sha256"]
            == "sha256:" + digest(patch["unified_diff"].encode()),
            "candidate_changed",
            Failure.CONFLICT,
        )
        # A dedicated worker with project-scoped Git credentials performs the
        # compare-and-create. The sandbox and the Bot never get a push key.
        ctx.registry.create(
            f"rsi/pr-jobs/{segment(ctx.environment)}/" + auth_id + ".json",
            encode(
                {
                    "id": auth_id,
                    "run_id": row["id"],
                    "patch": patch,
                    "review": review,
                    "branch": "codex/rsi-" + auth_id,
                }
            ),
        )
        receipt = {"status": "queued", "job_id": auth_id}
    return ctx.objects.write(record, receipt | {"at": now()}, immutable=True)
