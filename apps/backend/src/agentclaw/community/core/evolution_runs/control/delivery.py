"""Only owner-approved, paired, immutable candidates may cross this boundary."""

import asyncio

from agentclaw.community.core.bot_genome.errors import (
    Drifted,
    NotPromotable,
    RefConflict,
)
from agentclaw.community.core.bot_genome.models import (
    Provenance,
    ProvenanceKind,
    RefMover,
    RefUpdate,
    RevisionStatus,
)
from agentclaw.community.core.bot_genome.promotion.promotion_service_protocol import (
    ManualPromotionAuthorization,
)
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)

from .objects import digest, encode, now, require, segment
from .protocols import Failure, Rejected
from .repositories import verified_patches
from .review import review_evidence
from .submissions import candidate_id


def save_draft(registry, bot, rev, snapshot, review, *, editor_revision=None):
    """Keep publication separate. A competing edit must never be overwritten."""
    refs = {ref.name: ref.revision for ref in registry.list_refs(bot)}
    require(
        rev.status == RevisionStatus.CANDIDATE
        and rev.parent == snapshot.revision_ref
        and refs.get("active") == snapshot.active_base
        and (
            (editor_revision and snapshot.publication)
            or snapshot.draft_base in (None, rev.parent)
        ),
        "target_changed",
        Failure.CONFLICT,
    )
    target = editor_revision or rev.id
    if refs.get("draft") != target:
        require(
            refs.get("draft") == snapshot.draft_base, "target_changed", Failure.CONFLICT
        )
        try:
            registry.move_ref(
                bot,
                RefUpdate(
                    "draft", target, snapshot.draft_base, reason=review["reason"]
                ),
                actor=Provenance(ProvenanceKind.USER, review["operator"]),
                mover=RefMover.OWNER,
            )
        except RefConflict as exc:
            raise Rejected(Failure.CONFLICT, "target_changed") from exc
    return {
        "status": "draft",
        "revision": rev.id,
        "parent_revision": rev.parent,
        **({"draft_revision": target} if target != rev.id else {}),
    }


def authorized_evaluation(ctx, row):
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

    require(
        review_evidence(ctx, row, evaluated) == review.get("evidence_sha256"),
        "approval_stale",
        Failure.CONFLICT,
    )
    return evaluated, review


def deliver(ctx, row, op, seed=""):
    evaluated, review = authorized_evaluation(ctx, row)
    p = row["payload"]
    data = evaluated["payload"]
    spec = data["spec"]
    is_bot = bool(spec.get("bot_experience"))
    require((op == "apply") == is_bot, "target_mismatch")
    record = "deliveries/" + row["id"]
    draft_only = (spec.get("bot_experience") or {}).get("draft_only")
    if draft_only:
        prior = p.get("delivery")
        if prior and prior["status"] not in ("queued", "failed", "rolled_back"):
            return prior
    else:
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
        if spec["bot_experience"].get("draft_only"):
            from .draft_jobs import submit_draft

            return submit_draft(ctx, row, review, seed)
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
        patches = verified_patches(p["repo_patches"], p["mount_state"]["frozen_repos"])
        payload = (
            {"patch": patches[0]}
            if len(patches) == 1 and patches[0]["repo"] == ctx.cfg.repository
            else {"repo_patches": patches}
        )
        # A dedicated worker with project-scoped Git credentials performs the
        # compare-and-create. The sandbox and the Bot never get a push key.
        ctx.registry.create(
            f"rsi/pr-jobs/{segment(ctx.environment)}/" + auth_id + ".json",
            encode(
                {
                    "id": auth_id,
                    "run_id": row["id"],
                    **payload,
                    "review": review,
                    "branch": "codex/rsi-" + auth_id,
                }
            ),
        )
        receipt = {"status": "queued", "job_id": auth_id}
    return ctx.objects.write(record, receipt | {"at": now()}, immutable=True)
