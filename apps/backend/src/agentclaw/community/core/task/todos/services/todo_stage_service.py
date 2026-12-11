"""Product lifecycle orchestration for Bot and Human Todo stages."""

from __future__ import annotations

import asyncio
from typing import Any

from injector import inject

from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.models import SpaceRole
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    EventTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_progress_protocol import (
    RolloutProgressServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import (
    TodoCancelForbiddenError,
    TodoProductRuntimeStopError,
    TodoStateConflictError,
)
from agentclaw.community.core.task.todos.models import (
    TodoMode,
    TodoRecord,
    TodoStatus,
)
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)
from agentclaw.community.core.task.todos.stage_outcome_models import (
    TodoStageOutcome,
    TodoStageOutcomeKind,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    parse_product_rollouts,
)
from agentclaw.community.core.task.todos.stage_outcome_protocol import (
    TodoStageServiceProtocol,
)

_STOP_TIMEOUT_SECONDS = 5 * 60


class TodoStageService(TodoStageServiceProtocol):
    """Validate actors/credentials, then delegate atomic projection to A."""

    @inject
    def __init__(
        self,
        repository: TodoRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
        rollout_progress: RolloutProgressServiceProtocol,
    ) -> None:
        self._repository = repository
        self._space_access = space_access
        self._product_profiles = product_profiles
        self._rollout_progress = rollout_progress

    async def complete_human_stage(
        self,
        *,
        todo_id: str,
        stage_instance_id: str,
        actor_id: str,
        summary: str,
        idempotency_key: str,
        result: dict[str, Any] | None = None,
        env: str | None = None,
    ) -> TodoRecord:
        todo = self._repository.get_todo(todo_id=todo_id)
        self._space_access.require_space_member(
            space_id=todo.space_id, user_id=actor_id, env=env
        )
        stage = self._find_stage(todo_id=todo_id, stage_instance_id=stage_instance_id)
        if stage.stage_kind != "human":
            raise TodoStateConflictError(
                "Only a Human stage can be completed by a Human"
            )
        if actor_id != stage.owner_user_id:
            role = self._space_access.get_space_role(
                space_id=todo.space_id, user_id=actor_id
            )
            if role not in {
                SpaceRole.ADMIN,
                SpaceRole.OWNER,
                SpaceRole.ADMINISTRATOR,
            }:
                raise TodoStateConflictError(
                    "Only the stage owner or a Space admin can complete it"
                )
        if (
            stage.status is TodoStageStatus.COMPLETED
            and stage.last_outcome_key == idempotency_key
        ):
            return todo
        if todo.product_collet_id is not None and stage.stage_key.endswith(
            "__approval"
        ):
            # Product Bot-team review stages are auxiliary Human actions. Their
            # authority is the reviewing runtime stage, not the A-side current
            # visible Bot stage.
            if not summary.strip():
                raise TodoStateConflictError("completed Human stage requires a summary")
            await self._settle_product_stage_review(
                todo=todo,
                stage=stage,
                actor_id=actor_id,
                summary=summary,
                result=result,
                review_id=idempotency_key,
            )
            return self._repository.get_todo(todo_id=todo_id)
        if todo.current_stage_instance_id != stage_instance_id:
            raise TodoStateConflictError("Stage is not the current Todo stage")
        if stage.status is not TodoStageStatus.IN_PROGRESS:
            raise TodoStateConflictError("Only an active Human stage can be completed")
        if not summary.strip():
            raise TodoStateConflictError("completed Human stage requires a summary")
        return self._repository.apply_stage_outcome(
            outcome=TodoStageOutcome(
                todo_id=todo_id,
                stage_instance_id=stage_instance_id,
                outcome=TodoStageOutcomeKind.COMPLETED,
                summary=summary,
                idempotency_key=idempotency_key,
                result=dict(result or {}),
            )
        )

    async def _settle_product_stage_review(
        self,
        *,
        todo: TodoRecord,
        stage: TodoStageRecord,
        actor_id: str,
        summary: str,
        result: dict[str, Any] | None,
        review_id: str,
    ) -> None:
        visible_code = stage.stage_key.removesuffix("__approval")
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_product_review",
        )
        with actor_context_scope(context):
            rollouts = await self._product_profiles.query_collet_rollout(
                int(todo.product_collet_id),
                False,
            )
        runtime_stage = next(
            (
                stage
                for stage in parse_product_rollouts(rollouts).current.stages
                if stage.name == visible_code
            ),
            None,
        )
        if runtime_stage is None:
            raise TodoStateConflictError("Product stage for review was not found")
        if runtime_stage.status is not StatusEnum.RUN_FINISHED:
            raise TodoStateConflictError("Product stage is not waiting for review")

        approved = self._review_approved(result)
        await self._rollout_progress.report_internal(
            self._review_progress_event(runtime_stage, approved, summary),
            review_id,
        )

    @staticmethod
    def _review_approved(result: dict[str, Any] | None) -> bool:
        approved = True if result is None else result.get("approved", True)
        if not isinstance(approved, bool):
            raise TodoStateConflictError(
                "Product stage review requires a boolean result.approved"
            )
        return approved

    @staticmethod
    def _review_progress_event(
        runtime_stage: StageRollout,
        approved: bool,
        summary: str,
    ) -> ProgressEvent:
        reason = summary.strip() or ("人工审核通过" if approved else "人工审核不通过")
        event_type = (
            EventTypeEnum.ACCEPTANCE_SUCCEED
            if approved
            else EventTypeEnum.ACCEPTANCE_FAILED
        )
        return ProgressEvent(
            event_type,
            runtime_stage.stage_rollout_id,
            runtime_stage.artifacts,
            [
                AcceptanceResult(
                    condition="人工审核",
                    passed=approved,
                    reason=reason,
                )
            ],
            "" if approved else reason,
        )

    def resume(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> TodoRecord:
        todo = self._repository.get_todo(todo_id=todo_id)
        self._require_operator(todo, actor_id=actor_id, env=env)
        return self._repository.resume_todo(todo_id=todo_id)

    async def cancel(
        self,
        *,
        todo_id: str,
        actor_id: str,
        reason: str | None = None,
        env: str | None = None,
    ) -> TodoRecord:
        """Cancel a Todo, stopping a bound Product runtime before persisting."""
        todo = await asyncio.to_thread(
            self._load_cancel_target,
            todo_id=todo_id,
            actor_id=actor_id,
            env=env,
        )
        if todo.status is TodoStatus.COMPLETED:
            raise TodoStateConflictError("Completed Todos cannot be cancelled")
        if todo.status is TodoStatus.CANCELLED:
            # A repeated cancel is an idempotent read of the terminal state.
            return todo
        if todo.product_collet_id is not None and not await self._stop_product_runtime(
            todo=todo, actor_id=actor_id
        ):
            raise TodoStateConflictError("Product runtime did not confirm shutdown")
        try:
            return await asyncio.to_thread(
                self._repository.cancel_todo,
                todo_id=todo_id,
                reason=reason,
            )
        except TodoStateConflictError:
            # A concurrent retry may have persisted the same terminal state
            # after our pre-read. Return that state instead of conflicting.
            current = await asyncio.to_thread(
                self._repository.get_todo, todo_id=todo_id
            )
            if current.status is TodoStatus.CANCELLED:
                return current
            raise

    def _require_cancel_operator(
        self, todo: TodoRecord, *, actor_id: str, env: str | None
    ) -> None:
        """Cancellation belongs to the Todo owner (todo_owner binding) or a Space admin."""

        self._space_access.require_space_member(
            space_id=todo.space_id, user_id=actor_id, env=env
        )
        if todo.owner_id and actor_id == todo.owner_id:
            return
        role = self._space_access.get_space_role(
            space_id=todo.space_id, user_id=actor_id
        )
        if role not in {SpaceRole.ADMIN, SpaceRole.OWNER, SpaceRole.ADMINISTRATOR}:
            raise TodoCancelForbiddenError(
                "Todo cancellation requires its owner or a Space admin"
            )

    def _load_cancel_target(
        self, *, todo_id: str, actor_id: str, env: str | None
    ) -> TodoRecord:
        todo = self._repository.get_todo(todo_id=todo_id)
        self._require_cancel_operator(todo, actor_id=actor_id, env=env)
        return todo

    def mark_cancelled(
        self,
        *,
        todo_id: str,
        reason: str | None = None,
        env: str | None = None,
    ) -> TodoRecord:
        """Persist a cancellation already confirmed by the Product runtime."""
        del env
        return self._repository.cancel_todo(todo_id=todo_id, reason=reason)

    async def _stop_product_runtime(self, *, todo: TodoRecord, actor_id: str) -> bool:
        """Ask the bound Product runtime to stop; never mutates local state.

        The stable request id makes repeated cancellation idempotent at the
        protocol layer. Only an authoritative ``SHUTDOWN`` result (or an
        already stopped runtime) authorizes the caller to persist ``cancelled``.
        """
        collet_id = int(todo.product_collet_id)  # type: ignore[arg-type]
        request_id = f"todo_cancel:{todo.todo_id}:v1"
        context = ActorContext(
            actor=PrincipalRef("human", actor_id),
            source="todo_cancel",
        )
        try:
            with actor_context_scope(context):
                raw_rollouts = await asyncio.wait_for(
                    self._product_profiles.query_collet_rollout(collet_id, False),
                    timeout=_STOP_TIMEOUT_SECONDS,
                )
        except DomainError:
            # Preserve protocol/permission semantics (e.g. stale rollout 409).
            raise
        except TimeoutError as exc:
            raise TodoProductRuntimeStopError("Product runtime stop timed out") from exc
        except Exception as exc:  # noqa: BLE001 - runtime transport boundary
            raise TodoProductRuntimeStopError(
                "Product runtime state is unavailable"
            ) from exc

        if getattr(raw_rollouts, "stopped", False):
            return True

        if todo.mode is TodoMode.PLATFORM_AUTO:
            try:
                rollout_id = self._dsl_rollout_id(raw_rollouts)
            except Exception as exc:  # noqa: BLE001 - malformed runtime payload
                raise TodoProductRuntimeStopError(
                    "Product runtime returned an invalid rollout snapshot"
                ) from exc
            instruction = '{"kind":"stop"}'
        else:
            try:
                snapshot = parse_product_rollouts(raw_rollouts)
            except Exception as exc:  # noqa: BLE001 - malformed runtime payload
                raise TodoProductRuntimeStopError(
                    "Product runtime returned an invalid rollout snapshot"
                ) from exc
            rollout_id = snapshot.current_rollout_id
            instruction = EXPLICIT_STOP_COMMAND

        if rollout_id is None:
            # A pending platform_auto Collet has no rollout yet. Do not claim
            # shutdown: cancellation must remain unconfirmed until the protocol
            # can stop a live runtime and report it.
            raise TodoStateConflictError(
                "Product runtime has no active rollout; shutdown cannot be confirmed"
            )

        try:
            with actor_context_scope(context):
                result = await asyncio.wait_for(
                    self._product_profiles.interactive(
                        rollout_id, request_id, instruction
                    ),
                    timeout=_STOP_TIMEOUT_SECONDS,
                )
        except DomainError:
            # Preserve protocol/permission semantics (e.g. stale rollout 409).
            raise
        except TimeoutError as exc:
            raise TodoProductRuntimeStopError("Product runtime stop timed out") from exc
        except Exception as exc:  # noqa: BLE001 - runtime transport boundary
            raise TodoProductRuntimeStopError(
                "Product runtime stop request failed"
            ) from exc
        try:
            return AdjustTypeEnum(result.type) is AdjustTypeEnum.SHUTDOWN
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _dsl_rollout_id(raw_rollouts: Any) -> int | None:
        from agentclaw.community.core.task.todos.services.todo_dsl_projection import (
            dsl_heads,
        )

        heads = dsl_heads(raw_rollouts)
        if not heads:
            return None
        head_id = heads[0].get("id")
        return head_id if type(head_id) is int and head_id > 0 else None

    def _find_stage(self, *, todo_id: str, stage_instance_id: str):
        for stage in self._repository.list_stages(todo_id=todo_id):
            if stage.stage_instance_id == stage_instance_id:
                return stage
        raise TodoStateConflictError("Todo stage was not found")

    def _current_stage(self, *, todo_id: str, stage_instance_id: str):
        todo = self._repository.get_todo(todo_id=todo_id)
        if todo.current_stage_instance_id != stage_instance_id:
            raise TodoStateConflictError("Stage is not the current Todo stage")
        return self._find_stage(todo_id=todo_id, stage_instance_id=stage_instance_id)

    def _require_operator(
        self, todo: TodoRecord, *, actor_id: str, env: str | None
    ) -> None:
        self._space_access.require_space_member(
            space_id=todo.space_id, user_id=actor_id, env=env
        )
        if actor_id == todo.created_by:
            return
        if todo.template_id and todo.current_stage_instance_id:
            stage = self._find_stage(
                todo_id=todo.todo_id, stage_instance_id=todo.current_stage_instance_id
            )
            if actor_id == stage.owner_user_id:
                return
        role = self._space_access.get_space_role(
            space_id=todo.space_id, user_id=actor_id
        )
        if role not in {SpaceRole.ADMIN, SpaceRole.OWNER, SpaceRole.ADMINISTRATOR}:
            raise TodoStateConflictError(
                "Todo operation requires its creator, current stage owner, or a Space admin"
            )
