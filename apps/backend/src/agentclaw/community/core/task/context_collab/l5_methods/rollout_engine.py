"""Durable serial rollout driver and trusted internal progress ingress."""

import asyncio
from dataclasses import asdict, replace
from time import time
from secrets import choice
from uuid import uuid4
from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
    ContextCollabNotFoundError as Missing,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    ArtifactContentFile,
    ArtifactContentLink,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ClarificationRequiredEvent,
    ClarificationResultEvent,
    ProgressEvent,
    RolloutEvent,
    parse_rollout_event,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
    EventTypeEnum as E,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
    text,
)

from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutRepository,
    RolloutExecutionPort,
    ProductRuntimeAuthorization,
    ReportContext,
    SessionRoute,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_lifecycle import (
    replace_stage,
    apply_progress,
    TERMINAL,
)
from .multi_rollout_capabilities import UnavailableMultiRolloutIsolation
from .multi_rollout_state import candidate_for, stage_rollout, transitions, project
from .multi_rollout_execution import (
    active_rollout,
    plan_stage,
    reserve_dispatch,
    isolated_input,
    release_finished,
)


from agentclaw.community.log import get_logger
from .runtime_logging import runtime_logged
from .stage_task_input import render_stage_task_input
from .replanning_context import decode_replanning_context
from .readable_task_text import readable_lines

logger = get_logger()


class _RetryAllocation(Exception):
    pass


class RolloutEngine:
    def __init__(
        self,
        repository: RolloutRepository,
        execution: RolloutExecutionPort,
        authorization: ProductRuntimeAuthorization,
        isolation=UnavailableMultiRolloutIsolation(),
    ) -> None:
        self.repository, self.execution, self.authorization = (
            repository,
            execution,
            authorization,
        )

        self.isolation = isolation

    async def report_internal(self, event: RolloutEvent, request_id: str) -> dict:
        event = parse_rollout_event(event.to_dict())
        text(request_id, maximum=128)
        ingress_reader = ActorContext(
            PrincipalRef("human", "product-runtime-ingress"), "product_progress"
        )
        with actor_context_scope(ingress_reader):
            snapshot = await asyncio.to_thread(
                self.repository.locate, event.stage_rollout_id, "stage"
            )
        actor = ActorContext(
            PrincipalRef.from_dict(snapshot.owner.to_dict()), "product_progress"
        )
        with actor_context_scope(actor):
            context = ReportContext(actor, request_id)
            if isinstance(event, ProgressEvent):
                return await self.report(event, context)
            if isinstance(event, ClarificationRequiredEvent):
                return await self._require_clarification(event, context)
            return await self._complete_clarification(event, context)

    async def _require_clarification(
        self, event: ClarificationRequiredEvent, context: ReportContext
    ) -> dict:
        snapshot = await asyncio.to_thread(
            self.repository.locate, event.stage_rollout_id, "stage"
        )
        self.authorization.check("report", context.actor, snapshot.owner)
        record = next(
            item for item in snapshot.records if item.stage_id == event.stage_rollout_id
        )
        payload = {"event": event.to_dict(), "attempt": record.attempt}
        replay = await asyncio.to_thread(
            self.repository.replay,
            context.request_id,
            "clarification_required",
            payload,
            context.actor,
        )
        if replay is not None:
            return replay
        if snapshot.stopped:
            raise Conflict("stopped execution")
        rollout = stage_rollout(snapshot, event.stage_rollout_id)
        stage = next(
            item
            for item in rollout.stages
            if item.stage_rollout_id == event.stage_rollout_id
        )
        if stage.status is not S.RUNNING:
            raise Conflict("stage is not running")
        if record.dispatch_state != "delivered" or record.route is None:
            raise Conflict("stage has no bound Session route")
        result = {
            "accepted": True,
            "event_ref": f"evt_{uuid4().hex}",
            "stage_rollout_id": event.stage_rollout_id,
            "type": event.type,
        }
        try:
            return await asyncio.to_thread(
                self.repository.open_clarification,
                snapshot,
                snapshot.revision,
                request_id=context.request_id,
                payload=payload,
                context=context.actor,
                result=result,
                route=record.route,
            )
        except Conflict:
            replay = await asyncio.to_thread(
                self.repository.replay,
                context.request_id,
                "clarification_required",
                payload,
                context.actor,
            )
            if replay is None:
                raise
            return replay

    async def _complete_clarification(
        self, event: ClarificationResultEvent, context: ReportContext
    ) -> dict:
        payload = {"event": event.to_dict()}
        replay = await asyncio.to_thread(
            self.repository.replay,
            context.request_id,
            "clarification_result",
            payload,
            context.actor,
        )
        if replay is not None:
            return replay
        clarification = await asyncio.to_thread(
            self.repository.record_clarification_result,
            stage_rollout_id=event.stage_rollout_id,
            clarification_ref=event.clarification_ref,
            payload=payload,
            context=context.actor,
        )
        message_id = f"clarification:{event.clarification_ref}:result"
        resumed_route = await self.execution.resume(
            clarification.route,
            self._clarification_result_message(clarification),
            message_id,
            context.actor,
        )
        snapshot = await asyncio.to_thread(
            self.repository.locate, event.stage_rollout_id, "stage"
        )
        result = {
            "accepted": True,
            "clarification_ref": event.clarification_ref,
            "stage_rollout_id": event.stage_rollout_id,
            "type": event.type,
        }
        try:
            return await asyncio.to_thread(
                self.repository.close_clarification,
                snapshot,
                snapshot.revision,
                clarification_ref=event.clarification_ref,
                message_id=message_id,
                route=resumed_route,
                request_id=context.request_id,
                payload=payload,
                context=context.actor,
                result=result,
            )
        except Conflict:
            replay = await asyncio.to_thread(
                self.repository.replay,
                context.request_id,
                "clarification_result",
                payload,
                context.actor,
            )
            if replay is None:
                raise
            return replay

    @staticmethod
    def _clarification_result_message(clarification) -> str:
        participants = "、".join(clarification.participants) or "无"
        return (
            "需求确认已完成。\n\n"
            f"确认结果：{clarification.result}\n"
            f"确认结论：{clarification.conclusion}\n"
            f"参与人：{participants}\n"
            f"确认时间：{clarification.confirmed_at}"
        )

    @runtime_logged
    async def advance(
        self,
        collet_id: int,
        context,
        *,
        rollout_id: int = 0,
        retry_unknown_delivery: bool = False,
    ) -> None:
        for _ in range(32):
            try:
                return await self._advance(
                    collet_id, context, rollout_id, retry_unknown_delivery
                )
            except _RetryAllocation:
                logger.info(
                    "CONTEXT_COLLAB， rollout.advance.retry collet_id=%d rollout_id=%d reason=allocation_conflict",
                    collet_id,
                    rollout_id,
                )
                continue
        raise Conflict("candidate allocation contention; retry without dispatch")

    async def _advance(
        self, collet_id, context, rollout_id, retry_unknown_delivery=False
    ):
        snapshot = await asyncio.to_thread(self.repository.get_collet, collet_id)
        self.authorization.check("advance", context, snapshot.owner)
        if snapshot.stopped:
            logger.info(
                "CONTEXT_COLLAB， rollout.advance.skipped collet_id=%d reason=stopped",
                collet_id,
            )
            return
        if snapshot.multi:
            if snapshot.multi.phase in {"SUCCEEDED", "FAILED", "STOPPED"}:
                return
            current_quota = await asyncio.to_thread(
                self.isolation.require,
                snapshot.multi.policy.isolation_ref,
                snapshot.execution_ref,
                snapshot.specs,
                context,
            )
            if type(current_quota) is not int or not 1 <= current_quota <= 8:
                raise Invalid("installed tenant quota must be in 1..8")
            if int(time()) >= snapshot.multi.deadline:
                intents = transitions(snapshot, int(time()))
                await asyncio.to_thread(
                    self.repository.save,
                    snapshot,
                    snapshot.revision,
                    intents=tuple(intents),
                    release_slots=release_finished(snapshot),
                )
                return
        rollout = active_rollout(snapshot, rollout_id)
        logger.info(
            "CONTEXT_COLLAB， rollout.advance.loaded collet_id=%d rollout_id=%d revision=%d status=%s",
            collet_id,
            rollout.rollout_id,
            snapshot.revision,
            rollout.status.value,
        )
        if rollout.status in TERMINAL:
            return
        for stage in rollout.stages:
            spec = next(s for s in snapshot.specs if s.name == stage.name)
            if stage.status is S.RUN_FINISHED and spec.need_manual_review:
                # Completion is committed; only a review report may settle it.
                continue
            record = next(
                r for r in snapshot.records if r.stage_id == stage.stage_rollout_id
            )
            if stage.status is S.REVIEWING:
                # A review-required stage has a settled report. Runtime polling
                # must not regress it back to RUNNING/RUN_FINISHED.
                continue
            if record.dispatch_state == "unknown" and record.route is None:
                # Reconcile is an explicit host intent admitted after the delayed
                # outbox eligibility time. It remains restricted to an unbound
                # CREATE stage; the caller must reconcile any prior provider delivery.
                if not (retry_unknown_delivery and stage.status is S.CREATE):
                    raise Conflict(
                        "dispatch outcome unknown; explicit reconciliation required"
                    )
            if record.route and stage.status not in TERMINAL:
                self.execution.require(
                    snapshot.execution_ref, snapshot.acceptance_ref, snapshot.specs
                )
                state = await self.execution.observe(record.route)
                if state not in {
                    S.RUNNING.value,
                    S.RUN_FINISHED.value,
                    S.RUN_FAILED.value,
                }:
                    raise Invalid("unrecognized runtime observation")
                observed = S(state)
                logger.info(
                    "CONTEXT_COLLAB， rollout.stage.observed collet_id=%d rollout_id=%d stage_id=%d previous_status=%s observed_status=%s",
                    collet_id,
                    rollout.rollout_id,
                    stage.stage_rollout_id,
                    stage.status.value,
                    observed.value,
                )
                if stage.status is S.RUN_FINISHED and observed is S.RUNNING:
                    raise Conflict("runtime observation would regress a completed run")
                if observed is S.RUN_FAILED:
                    replace_stage(
                        snapshot,
                        replace(
                            stage,
                            status=S.RUN_FAILED,
                            error_msg="runtime reported execution failure",
                        ),
                    )
                else:
                    replace_stage(snapshot, replace(stage, status=observed))
                record.lease_until = int(time()) + 900
                intents = (
                    [{"kind": "advance-cand", "rollout_id": rollout.rollout_id}]
                    if snapshot.multi and observed is S.RUNNING
                    else ([{"kind": "advance"}] if observed is S.RUNNING else [])
                )
                if snapshot.multi:
                    intents.extend(transitions(snapshot, int(time())))
                try:
                    await asyncio.to_thread(
                        self.repository.save,
                        snapshot,
                        snapshot.revision,
                        intents=tuple(intents),
                        release_slots=release_finished(snapshot),
                    )
                except Conflict:
                    raise _RetryAllocation() from None
                return
        by_name = {s.name: s for s in rollout.stages}
        ready = next(
            (
                s
                for s in snapshot.specs
                if by_name[s.name].status is S.CREATE
                and all(by_name[d].status is S.ACCEPTANCE_SUCCEED for d in s.depends_on)
            ),
            None,
        )
        if ready is None:
            logger.info(
                "CONTEXT_COLLAB， rollout.advance.skipped collet_id=%d rollout_id=%d reason=no_ready_stage",
                collet_id,
                rollout.rollout_id,
            )
            return
        logger.info(
            "CONTEXT_COLLAB， rollout.stage.ready collet_id=%d rollout_id=%d stage_id=%d dependency_count=%d",
            collet_id,
            rollout.rollout_id,
            by_name[ready.name].stage_rollout_id,
            len(ready.depends_on),
        )
        instruction = ""
        if snapshot.multi:
            ready, instruction = plan_stage(snapshot, rollout, ready)
        stage = by_name[ready.name]
        record = next(
            r for r in snapshot.records if r.stage_id == stage.stage_rollout_id
        )
        eligible = []
        for candidate in ready.candidates:
            if candidate.agent_type != "bot":
                continue
            if (
                record.dispatch_state == "unknown"
                and record.continuation is None
                and (
                    candidate.agent_type != stage.assignee_type
                    or candidate.agent_id != stage.assignee_uuid
                )
            ):
                continue
            if record.continuation is not None and (
                candidate.agent_type != "bot"
                or candidate.agent_id
                not in {
                    record.continuation.bot_id,
                    f"{record.continuation.bot_id}:{record.continuation.owner_id}",
                }
            ):
                continue
            try:
                await asyncio.to_thread(
                    self.authorization.check_candidate, candidate, context, snapshot
                )
            except (Forbidden, Invalid) as exc:
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, rollout.candidate.skipped stage_id=%d error_type=%s",
                    stage.stage_rollout_id,
                    type(exc).__name__,
                )
                continue
            eligible.append(candidate)
        if not eligible:
            raise Invalid("no valid Bot execution candidate")
        selected = choice(eligible)
        self.execution.require(
            snapshot.execution_ref, snapshot.acceptance_ref, snapshot.specs
        )
        execution_context = ""
        acquire_slot = None
        if snapshot.multi:
            acquire, stopped = reserve_dispatch(snapshot, rollout)
            if snapshot.multi.phase in {"SUCCEEDED", "FAILED", "STOPPED"}:
                await asyncio.to_thread(
                    self.repository.save,
                    snapshot,
                    snapshot.revision,
                    intents=tuple(stopped),
                    release_slots=release_finished(snapshot),
                )
                return
            if acquire:
                acquire_slot = (
                    rollout.rollout_id,
                    min(snapshot.multi.tenant_quota, current_quota),
                )
            execution_context = await isolated_input(
                self.isolation, snapshot, rollout, selected, instruction, context
            )
        # A reconciliation must reuse the originally reserved provider payload,
        # including legacy JSON input and its business correlation identity.
        task_content = rollout.content
        if str(rollout.rollout_id) in snapshot.parents:
            iteration = decode_replanning_context(rollout.content)
            task_content = (
                iteration.render(ready.name, continuing=record.continuation is not None)
                if iteration is not None
                else "\n".join(readable_lines(rollout.content))
            )
        content = (
            stage.input
            if record.dispatch_state == "unknown"
            else render_stage_task_input(
                task_content,
                stage,
                ready,
                tuple(by_name[d] for d in ready.depends_on),
                execution_context,
            )
        )
        text(content)
        record.attempt = record.attempt or f"stage-execution:{stage.stage_rollout_id}"
        record.lease_until, record.dispatch_state = int(time()) + 900, "unknown"
        replace_stage(
            snapshot,
            replace(
                stage,
                assignee_type=selected.agent_type,
                assignee_uuid=(
                    record.continuation.bot_id
                    if record.continuation
                    else selected.agent_id
                ),
                input=content,
            ),
        )
        allocation_revision = snapshot.revision + 1
        # Slot, dispatch budget and unknown-delivery fence commit before IO.
        project(snapshot)
        try:
            await asyncio.to_thread(
                self.repository.save,
                snapshot,
                snapshot.revision,
                intents=(
                    {
                        "kind": "reconcile",
                        "stage_id": stage.stage_rollout_id,
                        "attempt": record.attempt,
                    },
                ),
                acquire_slot=acquire_slot,
            )
        except Conflict:
            raise _RetryAllocation() from None
        logger.info(
            "CONTEXT_COLLAB， rollout.stage.dispatch_reserved collet_id=%d rollout_id=%d stage_id=%d attempt=%r revision=%d",
            collet_id,
            rollout.rollout_id,
            stage.stage_rollout_id,
            record.attempt,
            allocation_revision,
        )
        continuation_args = (
            {"continuation": record.continuation}
            if record.continuation is not None
            else {}
        )
        route = await self.execution.start(
            snapshot.execution_ref,
            selected,
            content,
            record.attempt,
            context,
            **continuation_args,
        )
        if type(route) is not SessionRoute or any(
            type(v) is not str or not v.strip() for v in asdict(route).values()
        ):
            raise Invalid("executor did not return a complete real session route")
        if snapshot.multi:
            try:
                await self.isolation.verify_route(
                    snapshot.multi.policy.isolation_ref,
                    candidate_for(snapshot, rollout.rollout_id).namespace,
                    route,
                    context,
                )
            except BaseException:
                await asyncio.to_thread(
                    self.repository.late_delivery,
                    collet_id,
                    stage.stage_rollout_id,
                    record.attempt,
                    route,
                )
                raise
        # A sibling's revision update must NOT revoke this real delivery. Retry
        # only the route attachment, never start another provider run.
        for _ in range(32):
            current = await asyncio.to_thread(self.repository.get_collet, collet_id)
            live = next(
                r for r in current.records if r.stage_id == stage.stage_rollout_id
            )
            valid = (
                not current.stopped
                and live.attempt == record.attempt
                and live.dispatch_state != "revoked"
            )
            if current.multi:
                valid = (
                    valid
                    and current.multi.phase not in {"SUCCEEDED", "FAILED", "STOPPED"}
                    and candidate_for(current, rollout.rollout_id).generation
                    == current.multi.generation
                    and int(time()) < current.multi.deadline
                )
            else:
                valid = valid and current.current_rollout_id == rollout.rollout_id
            if not valid:
                await asyncio.to_thread(
                    self.repository.late_delivery,
                    collet_id,
                    stage.stage_rollout_id,
                    record.attempt,
                    route,
                )
                logger.info(
                    "CONTEXT_COLLAB， rollout.stage.late_delivery collet_id=%d rollout_id=%d stage_id=%d reconciliation=cancellation",
                    collet_id,
                    rollout.rollout_id,
                    stage.stage_rollout_id,
                )
                raise Conflict(
                    "dispatch completed after revocation; cancellation reconciliation recorded"
                )
            live.route, live.dispatch_state = route, "delivered"
            live.continuation = None
            active_roll = active_rollout(current, rollout.rollout_id)
            active = next(
                s
                for s in active_roll.stages
                if s.stage_rollout_id == stage.stage_rollout_id
            )
            replace_stage(
                current,
                replace(
                    active, assignee_uuid=route.bot_id, session_id=route.session_id
                ),
            )
            intent = (
                {"kind": "advance-cand", "rollout_id": rollout.rollout_id}
                if current.multi
                else {"kind": "advance"}
            )
            attachment_revision = current.revision + 1
            try:
                await asyncio.to_thread(
                    self.repository.save, current, current.revision, intents=(intent,)
                )
                logger.info(
                    "CONTEXT_COLLAB， rollout.stage.dispatch_committed collet_id=%d rollout_id=%d stage_id=%d revision=%d",
                    collet_id,
                    rollout.rollout_id,
                    stage.stage_rollout_id,
                    attachment_revision,
                )
                return
            except Invalid:
                # A real delivery exists even when isolation/session invariants
                # reject attachment. Preserve it for cancellation, never lose it.
                await asyncio.to_thread(
                    self.repository.late_delivery,
                    collet_id,
                    stage.stage_rollout_id,
                    record.attempt,
                    route,
                )
                raise
            except Conflict:
                if current.multi:
                    continue
                await asyncio.to_thread(
                    self.repository.late_delivery,
                    collet_id,
                    stage.stage_rollout_id,
                    record.attempt,
                    route,
                )
                raise
        await asyncio.to_thread(
            self.repository.late_delivery,
            collet_id,
            stage.stage_rollout_id,
            record.attempt,
            route,
        )
        raise Conflict("delivery attachment contention; cancellation recorded")

    @runtime_logged
    async def approve_stage_review(
        self, stage_rollout_id: int, review_id: str, context
    ) -> dict:
        # A Human approval is an explicit product fact; it never derives a new
        # acceptance event or a provider observation for the already settled Bot.
        positive_id(stage_rollout_id)
        text(review_id, maximum=128)
        snapshot = await asyncio.to_thread(
            self.repository.locate, stage_rollout_id, "stage"
        )
        self.authorization.check("review", context, snapshot.owner)
        payload = {"stage_rollout_id": stage_rollout_id, "review_id": review_id}
        replay = await asyncio.to_thread(
            self.repository.replay,
            review_id,
            "review_approval",
            payload,
            context,
        )
        if replay is not None:
            logger.info(
                "CONTEXT_COLLAB， rollout.review.replayed review_id=%r stage_id=%d",
                review_id,
                stage_rollout_id,
            )
            return replay
        if snapshot.stopped:
            raise Conflict("stopped execution", reason="terminal_stage")
        if snapshot.multi and int(time()) >= snapshot.multi.deadline:
            raise Conflict(
                "controller deadline expired; review cannot revive execution",
                reason="terminal_controller",
            )
        rollout = stage_rollout(snapshot, stage_rollout_id)
        stage = next(
            (
                stage
                for stage in rollout.stages
                if stage.stage_rollout_id == stage_rollout_id
            ),
            None,
        )
        if stage is None:
            raise Missing("product stage not found in this rollout")
        spec = next((spec for spec in snapshot.specs if spec.name == stage.name), None)
        if spec is None or not spec.review_required:
            raise Invalid("stage does not require Product review")
        if stage.status is not S.REVIEWING:
            # An approval for a stage outside its review window is a settled /
            # not-yet-reviewing product fact (the 409 contract's terminal
            # branch): retrying it can never open the window again.
            raise Conflict(
                "stage is not waiting for Product review", reason="terminal_stage"
            )
        clarification_reader = getattr(self.repository, "get_open_clarification", None)
        if (
            clarification_reader is not None
            and await asyncio.to_thread(clarification_reader, stage_rollout_id)
            is not None
        ):
            raise Conflict("stage is waiting for requirement clarification")
        revision = snapshot.revision
        replace_stage(snapshot, replace(stage, status=S.ACCEPTANCE_SUCCEED))
        intents: list[dict] = []
        if snapshot.multi:
            intents.extend(transitions(snapshot, int(time())))
            if rollout.status not in TERMINAL:
                intents.append(
                    {"kind": "advance-cand", "rollout_id": rollout.rollout_id}
                )
        else:
            intents.append({"kind": "advance"})
        result = {
            "accepted": True,
            "stage_rollout_id": stage_rollout_id,
            "type": "REVIEW_APPROVED",
            "revision": revision + 1,
        }
        committed = await asyncio.to_thread(
            self.repository.save,
            snapshot,
            revision,
            receipt=(review_id, "review_approval", payload, context, result),
            intents=tuple(intents),
            release_slots=release_finished(snapshot),
        )
        logger.info(
            "CONTEXT_COLLAB， rollout.review.committed collet_id=%d rollout_id=%d stage_id=%d review_id=%r revision=%d",
            snapshot.collet.id,
            rollout.rollout_id,
            stage_rollout_id,
            review_id,
            result["revision"],
        )
        return committed

    @runtime_logged
    async def report(self, event: ProgressEvent, context: ReportContext) -> dict:
        # Re-validate detached mutable lists, even for typed in-process callers.
        event = ProgressEvent.from_dict(event.to_dict())
        text(context.request_id, maximum=128)
        snapshot = await asyncio.to_thread(
            self.repository.locate, event.stage_rollout_id, "stage"
        )
        self.authorization.check("report", context.actor, snapshot.owner)
        record = next(
            r for r in snapshot.records if r.stage_id == event.stage_rollout_id
        )
        # Stage IDs are immutable across successor executions. Use the stored
        # allocation, including for historical receipt replay; callers do not
        # discover or claim an execution attempt.
        payload = {
            "event": event.to_dict(),
            "attempt": record.attempt,
        }
        replay = await asyncio.to_thread(
            self.repository.replay,
            context.request_id,
            "progress",
            payload,
            context.actor,
        )
        if replay is not None:
            logger.info(
                "CONTEXT_COLLAB， rollout.report.replayed request_id=%r stage_id=%d",
                context.request_id,
                event.stage_rollout_id,
            )
            return replay
        clarification_reader = getattr(self.repository, "get_open_clarification", None)
        if (
            clarification_reader is not None
            and await asyncio.to_thread(clarification_reader, event.stage_rollout_id)
            is not None
        ):
            raise Conflict("stage is waiting for requirement clarification")
        # Preserve historical labels/files and exact receipt replays, but reject
        # noncanonical new facts before evidence verification or any writes.
        for artifact in event.artifacts:
            if (
                isinstance(artifact.content, ArtifactContentFile)
                and not artifact.content.artifact_id
            ):
                raise Invalid(
                    "file artifact content.artifact_id is required; upload the file first"
                )
            expected_type = {
                ArtifactContentText: "text",
                ArtifactContentLink: "link",
                ArtifactContentFile: "file",
            }[type(artifact.content)]
            if artifact.type != expected_type:
                raise Invalid(
                    "artifact.type must match content shape: "
                    f"expected {expected_type!r}; allowed types are text, link, file"
                )
        if snapshot.multi and int(time()) >= snapshot.multi.deadline:
            raise Conflict(
                "controller deadline expired; progress cannot revive execution",
                reason="terminal_controller",
            )
        if snapshot.stopped:
            raise Conflict("stopped execution", reason="terminal_stage")
        revision = snapshot.revision
        logger.info(
            "CONTEXT_COLLAB， rollout.report.loaded collet_id=%d stage_id=%d request_id=%r revision=%d",
            snapshot.collet.id,
            event.stage_rollout_id,
            context.request_id,
            revision,
        )
        rollout = stage_rollout(snapshot, event.stage_rollout_id)
        stage = next(
            (s for s in rollout.stages if s.stage_rollout_id == event.stage_rollout_id),
            None,
        )
        reviewing_completed_stage = (
            stage is not None
            and stage.status is S.RUN_FINISHED
            and any(
                spec.name == stage.name and spec.need_manual_review
                for spec in snapshot.specs
            )
            and context.actor.actor.principal_type == "human"
            and event.type in {E.ACCEPTANCE_SUCCEED, E.ACCEPTANCE_FAILED}
        )
        if (
            stage is None
            or not record.attempt
            or record.lease_until <= 0
            # Review settles an already committed completion, not a running
            # executor; its old execution lease need not still be live.
            or (record.lease_until < int(time()) and not reviewing_completed_stage)
            or record.dispatch_state != "delivered"
            or record.route is None
        ):
            raise Conflict(
                "historical, revoked, unbound or expired allocation",
                reason="historical_candidate",
            )
        text(record.attempt, maximum=128)
        spec = next(s for s in snapshot.specs if s.name == stage.name)
        if event.type in {E.RUN_FAILED, E.RUN_FINISHED}:
            actor = context.actor.actor
            if actor.principal_type != "human" and (
                actor.principal_type,
                actor.principal_id,
            ) != (
                stage.assignee_type,
                stage.assignee_uuid,
            ):
                raise Forbidden(
                    "execution fact must come from an authenticated user or allocated executor"
                )
        else:
            await self.execution.verify(
                snapshot.acceptance_ref,
                record.route,
                spec.conditions,
                event.artifacts,
                event.acceptances,
                context.actor,
            )
        if snapshot.multi:
            candidate = candidate_for(snapshot, rollout.rollout_id, active=True)
            await self.isolation.verify_artifacts(
                snapshot.multi.policy.isolation_ref,
                candidate.namespace,
                event.artifacts,
                context.actor,
            )
        previous_status = stage.status.value
        apply_progress(snapshot, event, review_required=spec.review_required)
        intents = []
        if snapshot.multi:
            intents.extend(transitions(snapshot, int(time())))
            if event.type is E.ACCEPTANCE_SUCCEED and rollout.status not in TERMINAL:
                intents.append(
                    {"kind": "advance-cand", "rollout_id": rollout.rollout_id}
                )
        elif event.type is E.ACCEPTANCE_SUCCEED and stage.status is not S.REVIEWING:
            intents.append({"kind": "advance"})
        result = {
            "accepted": True,
            "stage_rollout_id": event.stage_rollout_id,
            "type": event.type.value,
            "revision": revision + 1,
        }
        try:
            committed = await asyncio.to_thread(
                self.repository.save,
                snapshot,
                revision,
                receipt=(
                    context.request_id,
                    "progress",
                    payload,
                    context.actor,
                    result,
                ),
                intents=tuple(intents),
                release_slots=release_finished(snapshot),
            )
        except Conflict:
            # An identical report may have committed after the receipt read.
            # Replay only that fact; never overwrite a competing state change.
            replay = await asyncio.to_thread(
                self.repository.replay,
                context.request_id,
                "progress",
                payload,
                context.actor,
            )
            if replay is None:
                raise
            logger.info(
                "CONTEXT_COLLAB， rollout.report.replayed request_id=%r stage_id=%d reason=concurrent_commit",
                context.request_id,
                event.stage_rollout_id,
            )
            return replay
        logger.info(
            "CONTEXT_COLLAB， rollout.report.committed collet_id=%d rollout_id=%d stage_id=%d request_id=%r event_type=%s previous_status=%s revision=%d intent_count=%d controller_phase=%s",
            snapshot.collet.id,
            rollout.rollout_id,
            event.stage_rollout_id,
            context.request_id,
            event.type.value,
            previous_status,
            result["revision"],
            len(intents),
            snapshot.multi.phase if snapshot.multi else "not_reconstructed",
        )
        if event.type is E.ACCEPTANCE_SUCCEED and getattr(
            self.repository, "dispatches_on_progress", False
        ):
            # A verified progress fact has already committed. Do not make
            # it retry merely because the *next* independent network dispatch
            # failed; record that transition separately for operators.
            committed["advanced_after_progress"] = False
            try:
                worker_context = ActorContext(snapshot.owner, "product_worker")
                with actor_context_scope(worker_context):
                    await self.advance(snapshot.collet.id, worker_context)
                committed["advanced_after_progress"] = True
                logger.info(
                    "CONTEXT_COLLAB， rollout.report.advance_returned collet_id=%d stage_id=%d request_id=%r",
                    snapshot.collet.id,
                    event.stage_rollout_id,
                    context.request_id,
                )
            except Exception as exc:
                logger.error(
                    "CONTEXT_COLLAB_ERROR, rollout.report.advance_failed collet_id=%d rollout_id=%d stage_id=%d error_type=%s progress_committed=true recovery=durable_intent",
                    snapshot.collet.id,
                    snapshot.current_rollout_id,
                    event.stage_rollout_id,
                    type(exc).__name__,
                )
        return committed
