"""Explicit host-scheduled, leased outbox pump; concurrent external candidate IO."""

import asyncio
from dataclasses import asdict

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict as Conflict,
)
from .rollout_contracts import SessionRoute
from .rollout_lifecycle import TERMINAL
from .multi_rollout_execution import DurableSwarmMethodRun
from .multi_rollout_contracts import FINAL_PHASES


from agentclaw.community.log import get_logger
from .runtime_logging import runtime_logged

logger = get_logger()


class RolloutIntentWorker:
    def __init__(self, repository, engine, execution, multi_rollout=None):
        self.repository, self.engine, self.execution = repository, engine, execution
        self.multi_rollout = multi_rollout
        self.runs = DurableSwarmMethodRun(engine)

    @runtime_logged
    async def run_once(self, limit: int = 20) -> int:
        intents = await asyncio.to_thread(self.repository.pending_intents, limit)
        logger.info(
            "CONTEXT_COLLAB， worker.intents.loaded count=%d limit=%d",
            len(intents),
            limit,
        )
        # Legacy profiles still use their revision-superseding serial path.
        # Candidate allocation/tenant admission is durably arbitrated before IO.
        legacy = [i for i in intents if "run_id" not in i]
        completed = sum([await self._run(intent) for intent in legacy])
        results = await asyncio.gather(
            *(self._run(intent) for intent in intents if "run_id" in intent),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        processed = completed + sum(results)
        logger.info(
            "CONTEXT_COLLAB， worker.intents.processed loaded=%d processed=%d",
            len(intents),
            processed,
        )
        return processed

    @runtime_logged
    async def check_deadlines(self, limit=20):
        ids = await asyncio.to_thread(self.repository.due_collets, limit)
        if self.multi_rollout is None and ids:
            raise Conflict("MultiRollout deadline controller is not installed")
        for identity in ids:
            await self.multi_rollout.tick(identity)
        return len(ids)

    @runtime_logged
    async def _run(self, intent):
        fence = await asyncio.to_thread(self.repository.claim_intent, intent["id"])
        if not fence:
            logger.info(
                "CONTEXT_COLLAB， worker.intent.skipped intent_id=%d reason=not_claimable",
                intent["id"],
            )
            return 0
        logger.info(
            "CONTEXT_COLLAB， worker.intent.claimed intent_id=%d collet_id=%d kind=%s revision=%d",
            intent["id"],
            intent["collet_id"],
            intent["kind"],
            intent["revision"],
        )
        try:
            snapshot = await asyncio.to_thread(
                self.repository.get_collet, intent["collet_id"]
            )
            context = ActorContext(snapshot.owner, "product_worker")
            if intent["kind"] == "cancel":
                cancellation_state = None
                stale_revision = snapshot.revision != intent["revision"]
                if stale_revision and not self._cancellation_intent_is_live(
                    snapshot, intent
                ):
                    # Never issue a provider side effect for an already superseded
                    # business revision.  A pending/requested cancellation may
                    # legitimately change the aggregate revision when its request
                    # outcome is persisted; matching immutable delivery identity
                    # is the fence for retrying that same request.
                    state = "superseded"
                else:
                    confirmed = await self.execution.cancel(
                        SessionRoute(**intent["route"])
                    )
                    if confirmed is not True:
                        # OpenAPI cancel acknowledges only a request. A subsequent
                        # actual terminal observation settles external occupancy;
                        # it never fabricates a cancelled business event.
                        observed = await self.execution.observe(
                            SessionRoute(**intent["route"])
                        )
                        confirmed = observed in {"RUN_FINISHED", "RUN_FAILED"}
                    cancellation_state = (
                        "confirmed" if confirmed is True else "requested"
                    )
                    record_cancellation = getattr(
                        self.repository, "record_cancellation", None
                    )
                    if callable(record_cancellation):
                        record_cancellation(
                            intent["stage_id"],
                            cancellation_state,
                            revision=intent["revision"],
                        )
                if snapshot.multi and cancellation_state is not None:
                    self._require_multi()
                    await self.multi_rollout.record_cancellation(
                        snapshot.collet.id, intent["stage_id"], cancellation_state
                    )
                state = (
                    "superseded"
                    if cancellation_state is None
                    else ("done" if confirmed is True else "requested")
                )
            elif intent["kind"] == "reconcile" and getattr(
                self.repository, "reconciles_unknown_delivery", False
            ):
                stage_id = intent.get("stage_id")
                stage = next(
                    (
                        stage
                        for stage in snapshot.current().stages
                        if stage.stage_rollout_id == stage_id
                    ),
                    None,
                )
                record = next(
                    (
                        record
                        for record in snapshot.records
                        if record.stage_id == stage_id
                    ),
                    None,
                )
                if (
                    stage is None
                    or stage.session_id
                    or record is None
                    or record.dispatch_state != "unknown"
                    or record.route is not None
                ):
                    state = "superseded"
                else:
                    # This is an explicitly admitted reconcile, after its delayed
                    # eligibility time. Reusing the deterministic provider key makes
                    # the possible duplicate send idempotent at OpenAPI.
                    await self.engine.advance(
                        snapshot.collet.id,
                        context,
                        retry_unknown_delivery=True,
                    )
                    state = "done"
            elif snapshot.multi:
                self._require_multi()
                state = await self._multi(intent, snapshot, context)
            elif snapshot.revision != intent["revision"]:
                logger.info(
                    "CONTEXT_COLLAB， worker.intent.superseded intent_id=%d expected_revision=%d actual_revision=%d",
                    intent["id"],
                    intent["revision"],
                    snapshot.revision,
                )
                state = "superseded"
            else:
                await self.engine.advance(intent["collet_id"], context)
                state = "done"
        except Conflict as exc:
            # Safe CAS contention/in-flight work is retryable, not discarded due
            # to an unrelated sibling's aggregate revision.
            logger.warning(
                "CONTEXT_COLLAB_ERROR, worker.intent.retry intent_id=%d kind=%s error_type=%s",
                intent["id"],
                intent.get("kind", "unknown"),
                type(exc).__name__,
            )
            await asyncio.to_thread(
                self.repository.finish_intent, intent["id"], "requested", fence
            )
            return 0
        except BaseException:
            await asyncio.to_thread(
                self.repository.finish_intent, intent["id"], "unknown", fence
            )
            raise
        await asyncio.to_thread(
            self.repository.finish_intent, intent["id"], state, fence
        )
        logger.info(
            "CONTEXT_COLLAB， worker.intent.finished intent_id=%d collet_id=%d kind=%s state=%s",
            intent["id"],
            intent["collet_id"],
            intent["kind"],
            state,
        )
        return 1

    @staticmethod
    def _cancellation_intent_is_live(snapshot, intent) -> bool:
        """Keep only the same immutable delivery retryable after a revision bump."""

        stage_id = intent.get("stage_id")
        if type(stage_id) is not int:
            return False
        stage = next(
            (
                stage
                for stage in snapshot.current().stages
                if stage.stage_rollout_id == stage_id
            ),
            None,
        )
        record = next(
            (record for record in snapshot.records if record.stage_id == stage_id),
            None,
        )
        route = intent.get("route")
        expected_attempt = intent.get("attempt") or (
            route.get("run_id") if type(route) is dict else ""
        )
        actual_route = (
            None if record is None or record.route is None else asdict(record.route)
        )
        if (
            stage is None
            or record is None
            or stage.status in TERMINAL
            or not record.attempt
            or record.attempt != expected_attempt
            or (actual_route is not None and actual_route != route)
        ):
            return False
        if snapshot.multi is not None:
            latest = snapshot.multi.cancellations.get(str(stage_id))
            if latest not in {"pending", "requested"}:
                return False
        return True

    def _require_multi(self):
        if self.multi_rollout is None:
            raise Conflict("MultiRollout worker capabilities are not installed")

    async def _multi(self, intent, snapshot, context):
        c, kind = snapshot.multi, intent["kind"]
        if kind == "reconcile":
            record = next(
                r for r in snapshot.records if r.stage_id == intent["stage_id"]
            )
            return (
                "done"
                if record.route and record.dispatch_state == "delivered"
                else "unknown"
            )
        if c.phase in FINAL_PHASES or intent.get("generation") != c.generation:
            return "superseded"
        if kind == "advance-cand":
            self.runs.require(snapshot)
            await self.runs.advance(snapshot.collet.id, intent["rollout_id"], context)
            await self.multi_rollout.tick(snapshot.collet.id)
        elif kind == "control":
            await self.multi_rollout.tick(snapshot.collet.id)
        elif kind == "select":
            await self.multi_rollout.select(snapshot.collet.id, context)
        elif kind == "adapt":
            await self.multi_rollout.adapt(snapshot.collet.id, context)
        elif kind == "notify":
            if c.phase != "WAITING_FEEDBACK" or intent["key"] in c.notifications:
                return "superseded"
            logger.info(
                "CONTEXT_COLLAB， worker.notification.dispatch collet_id=%d rollout_id=%d deadline=%d",
                snapshot.collet.id,
                intent["rollout_id"],
                intent["deadline"],
            )
            await self.multi_rollout.notifications.notify(
                intent["key"],
                snapshot.collet.id,
                intent["rollout_id"],
                intent["deadline"],
                context,
            )
            # Host notification is idempotent by key; lease recovery can repeat
            # delivery, but can neither reset its deadline nor create two notices.
            await self.multi_rollout.record_notification(
                snapshot.collet.id, intent["key"]
            )
        return "done"
