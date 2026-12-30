"""Durable owner-approved draft delivery. Queue payloads contain identifiers only."""

import asyncio
import json
from contextlib import contextmanager

from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)
from agentclaw.community.core.evolution_runs.protocols import RunConflict
from agentclaw.community.core.task_queue.types import Complete, Fail, Retry
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

from .objects import digest, encode, now, require, segment
from .protocols import Actor, DraftJournal, Failure, Rejected

TASK = "rsi.bot_draft.apply"


def current_receipt(ctx, rid):
    return ctx.row(rid)["payload"].get("delivery")


def import_legacy(ctx, row):
    """Import an approved pre-journal receipt once, before any new attempt."""
    p = row["payload"]
    if (
        "delivery" in p
        or (p.get("review") or {}).get("decision") != "approve"
        or not (p["spec"].get("bot_experience") or {}).get("draft_only")
    ):
        return row
    receipt = _legacy_receipt(ctx, row["id"])
    if not isinstance(ctx.journal, DraftJournal):
        # Preserve read access during rollout without claiming a durable import.
        return row | {"payload": p | {"delivery": receipt}}
    try:
        return ctx.journal.record_delivery(row, receipt)
    except RunConflict:
        latest = ctx.journal.get(row["scope"], row["id"])
        require(
            latest and "delivery" in latest["payload"], "run_conflict", Failure.CONFLICT
        )
        return latest


def _legacy_receipt(ctx, rid):
    receipt = ctx.objects.read("deliveries/" + rid, True)
    if receipt:
        if receipt.get("status") == "draft" and not receipt.get("editor_verified"):
            return receipt | {"status": "reference_only"}
        return receipt
    job = ctx.objects.read("draft-requests/" + rid, True)
    if job:
        return ctx.objects.read("draft-results/" + segment(job["attempt"]), True) or job
    return None


def submit_draft(ctx, row, review, seed):
    require(
        ctx.draft_queue is not None, "draft_delivery_unavailable", Failure.UNAVAILABLE
    )
    require(
        isinstance(ctx.journal, DraftJournal),
        "draft_journal_unavailable",
        Failure.UNAVAILABLE,
    )
    rid = row["id"]
    previous = row["payload"].get("delivery")
    review_digest = digest(encode(review))
    if previous and previous["status"] == "queued":
        # Re-submit an unacknowledged request under exactly the same queue key.
        require(
            previous["review_digest"] == review_digest,
            "approval_stale",
            Failure.CONFLICT,
        )
        job = previous
        attempt = job["attempt"]
    elif previous and previous["status"] not in ("failed", "rolled_back"):
        return previous
    else:
        attempt = digest(encode([rid, review, seed, previous and previous["attempt"]]))
        job = {
            "status": "queued",
            "attempt": attempt,
            "at": now(),
            "evaluation_id": review["evaluation_id"],
            "review_digest": review_digest,
        }
        if (
            previous
            and previous.get("successor")
            and previous["review_digest"] == review_digest
        ):
            job["successor"] = previous["successor"]
        ctx.journal.record_delivery(row, job)
    payload = ctx.ownership | {
        "run_id": rid,
        "attempt": attempt,
        "review_digest": review_digest,
    }
    try:
        ctx.draft_queue().enqueue(
            TASK, payload, deadline_seconds=1800, idempotency_key="rsi-draft:" + attempt
        )
    except Exception as exc:
        # Never mask a worker's in-flight or completed result on a lost acknowledgement.
        raise Rejected(Failure.UNAVAILABLE, "draft_queue_unavailable") from exc
    return job


def evidence(ctx, row, evaluation):
    p = evaluation["payload"]
    root = "rsi/runs/" + segment(evaluation["id"]) + "/"
    raw = ctx.registry.read(root + "output/candidate/genome_patch.json")
    expected = row["payload"]["candidate"]["patch_sha256"]
    require(
        raw and "sha256:" + digest(raw) == expected == p["candidate"]["patch_sha256"],
        "candidate_changed",
        Failure.CONFLICT,
    )
    for path, key in (
        ("evaluation/pair.json", "bot_eval_pair"),
        ("evaluation/comparison.json", "comparison"),
    ):
        data = ctx.registry.read(root + "eval/output/" + path)
        require(
            data
            and "sha256:" + digest(data) == p["evidence"][path]
            and json.loads(data) == p[key],
            "approval_stale",
            Failure.CONFLICT,
        )
    for path, expected in p["evidence"].items():
        if path in ("evaluation/pair.json", "evaluation/comparison.json"):
            continue
        require(
            path in ("evaluation/genome.diff", "evaluation/SOUL.md.diff"),
            "approval_stale",
            Failure.CONFLICT,
        )
        data = ctx.registry.read(root + "eval/output/" + path)
        require(
            data and "sha256:" + digest(data) == expected,
            "approval_stale",
            Failure.CONFLICT,
        )
    pair = p["bot_eval_pair"]
    require(
        pair["parent"]["revision"] == p["parent_revision"]
        and pair["candidate"]["revision"] == p["candidate_revision"],
        "approval_stale",
        Failure.CONFLICT,
    )
    return raw, pair


class DraftWorker(LifecycleBase):
    task_type = TASK

    def __init__(self, *, handlers, service, editor):
        self.handlers, self.service, self.editor = handlers, service, editor

    async def bootstrap(self):
        self.handlers.register(self, wake_on_enqueue=True)

    @contextmanager
    def context(self, payload):
        service = self.service()
        require(
            payload["tenant"] == service.tenant
            and payload["environment"] == service.environment,
            "access_denied",
            Failure.DENIED,
        )
        with avernet_tenant_scope(service.tenant):
            actor = Actor(service.tenant, segment(payload["owner"]))
            ctx = service.context(actor)
            yield ctx, segment(payload["run_id"]), segment(payload["attempt"])

    def handle(self, payload):
        try:
            with self.context(payload) as (ctx, rid, attempt):
                return self._handle(ctx, rid, attempt, payload)
        except Rejected:
            return Fail("draft_request_denied")
        except Exception:
            return Retry(error="draft_worker_unavailable")

    def _handle(self, ctx, rid, attempt, payload):
        from .delivery import authorized_evaluation

        row = ctx.row(rid)
        job = row["payload"].get("delivery")
        if (
            not job
            or job.get("attempt") != attempt
            or job["status"] not in ("queued", "upgrading", "applying")
        ):
            return Complete()
        if not isinstance(ctx.journal, DraftJournal):
            return Retry(error="draft_journal_unavailable")
        resume = job["status"] == "applying"
        try:
            evaluation, review = authorized_evaluation(ctx, row)
            require(
                payload["review_digest"]
                == job["review_digest"]
                == digest(encode(review)),
                "approval_stale",
                Failure.CONFLICT,
            )
            p = evaluation["payload"]
            snapshot = BotExperienceSnapshotSpec(**p["spec"]["bot_experience"])
            bot = ctx.resolve_bot(snapshot)
            require(
                snapshot.draft_only
                and bot.bot_type == "service"
                and bot.owner_id == snapshot.actor_id == ctx.actor.owner,
                "owner_required",
                Failure.DENIED,
            )
            raw, pair = evidence(ctx, row, evaluation)
            editor = self.editor()

            def mark_applying(*, upgrading=False, successor=None):
                nonlocal row, job
                # The upgrade may restart the editor but cannot write candidate files.
                # Fence each side effect separately. Never repeat a lost upgrade.
                if successor is not None:
                    require(
                        row["payload"]["delivery"]["status"] == "upgrading",
                        "draft_publication_conflict",
                        Failure.CONFLICT,
                    )
                    row = ctx.journal.record_delivery(
                        row, row["payload"]["delivery"] | {"successor": list(successor)}
                    )
                    job = row["payload"]["delivery"]
                    return
                if upgrading:
                    require(
                        job["status"] == "queued",
                        "draft_publication_conflict",
                        Failure.CONFLICT,
                    )
                status = "upgrading" if upgrading else "applying"
                row = ctx.journal.record_delivery(row, job | {"status": status})

            async def execute():
                async with asyncio.timeout(900):
                    return await editor.apply(
                        ctx,
                        bot,
                        snapshot,
                        review,
                        pair,
                        p["candidate_revision"],
                        raw,
                        resume=resume,
                        delivery=job,
                        mark_applying=mark_applying,
                    )

            receipt = asyncio.run(execute())
        except RunConflict:
            return Retry(error="draft_request_changed")
        except Rejected as exc:
            if exc.code == "apply_busy":
                return Retry(error="apply_busy")
            status = {
                "draft_rolled_back": "rolled_back",
                "draft_recovery_required": "recovery_required",
            }.get(exc.code, "failed")
            # A known publication or content conflict still needs inspection.
            # A transient pre-write failure can safely start a fresh attempt.
            drift = job["status"] == "upgrading" and exc.code in (
                "target_changed",
                "draft_publication_conflict",
                "draft_not_ready",
            )
            if (resume or drift) and status == "failed":
                status = "recovery_required"
            ctx.journal.record_delivery(
                row, job | {"status": status, "error_code": exc.code, "at": now()}
            )
            return Complete()
        except Exception:
            ctx.journal.record_delivery(
                row,
                job
                | {
                    "status": "recovery_required" if resume else "failed",
                    "error_code": "draft_delivery_failed",
                    "at": now(),
                },
            )
            return Complete()
        ctx.journal.record_delivery(row, job | receipt | {"at": now()})
        return Complete()

    def on_give_up(self, task):
        try:
            self._expire(task.payload)
        except (Rejected, RunConflict):
            # A stale task or revoked operator must not regain access via task expiry.
            return

    def _expire(self, payload):
        with self.context(payload) as (ctx, rid, attempt):
            row = ctx.row(rid)
            job = row["payload"].get("delivery")
            if (
                job
                and isinstance(ctx.journal, DraftJournal)
                and job.get("attempt") == attempt
                and job["status"] in ("queued", "upgrading", "applying")
            ):
                status = (
                    "recovery_required" if job["status"] == "applying" else "failed"
                )
                ctx.journal.record_delivery(
                    row,
                    job
                    | {
                        "status": status,
                        "error_code": "draft_task_expired",
                        "at": now(),
                    },
                )
