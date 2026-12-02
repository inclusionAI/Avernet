"""Project Todo stages and Product runtime facts into a stable Progress VO."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
    TodoProgressProjectionRepositoryProtocol,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import TodoNotFoundError
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_TODO_ID_LENGTH,
    TodoRecord,
    TodoMode,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    build_single_bot_stage,
    TodoRuntimeKind,
    resolve_todo_runtime_kind,
)
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgress,
    TodoProgressBlocker,
    TodoProgressOutput,
    TodoProgressStageStatus,
    TodoProgressStep,
    TodoRolloutSummary,
    TodoStageProgress,
)
from agentclaw.community.core.task.todos.progress_projection_models import (
    TodoProgressProjectionStepRecord,
    visible_projection_steps,
)
from agentclaw.community.core.task.todos.product_progress_protocol import (
    TodoProductProgressServiceProtocol,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)

_LOG = logging.getLogger(__name__)
_DEFAULT_MESSAGE_LIMIT = 50
_MAX_MESSAGE_LIMIT = 200
_MAX_SAFE_TEXT_LENGTH = 500


@dataclass(frozen=True)
class ProductRolloutSnapshot:
    """Validated runtime result retained in one request only."""

    revision: int
    current_rollout_id: int
    stopped: bool
    rollouts: tuple[ColletRollout, ...]
    current: ColletRollout
    control: dict[str, Any] | None = None


def parse_product_rollouts(value: Any) -> ProductRolloutSnapshot:
    """Read the transport metadata carrier without trusting list position."""
    revision = getattr(value, "revision", None)
    current_rollout_id = getattr(value, "current_rollout_id", None)
    stopped = getattr(value, "stopped", None)
    if type(revision) is not int or type(current_rollout_id) is not int:
        raise ValueError("Product rollout metadata is unavailable")
    if type(stopped) is not bool or not isinstance(value, list):
        raise ValueError("Product rollout metadata is unavailable")
    control = getattr(value, "multi_rollout_control", None)
    if control is not None and type(control) is not dict:
        raise ValueError("Product MultiRollout control metadata is invalid")
    rollouts = tuple(value)
    current = next(
        (rollout for rollout in rollouts if rollout.rollout_id == current_rollout_id),
        None,
    )
    if current is None:
        raise ValueError("Product current rollout is outside the returned list")
    return ProductRolloutSnapshot(
        revision=revision,
        current_rollout_id=current_rollout_id,
        stopped=stopped,
        rollouts=rollouts,
        current=current,
        control=control,
    )


def map_product_stage_status(status: Any) -> TodoProgressStageStatus:
    """Exhaustively map the closed runtime enum; unknown values fail closed."""
    if status is StatusEnum.CREATE:
        return TodoProgressStageStatus.NOT_STARTED
    if status is StatusEnum.RUNNING:
        return TodoProgressStageStatus.IN_PROGRESS
    if status is StatusEnum.RUN_FINISHED:
        return TodoProgressStageStatus.PENDING_ACTION
    if status is StatusEnum.REVIEWING:
        return TodoProgressStageStatus.REVIEWING
    if status is StatusEnum.RUN_FAILED:
        return TodoProgressStageStatus.INTERRUPTED
    if status is StatusEnum.ACCEPTANCE_SUCCEED:
        return TodoProgressStageStatus.COMPLETED
    if status is StatusEnum.ACCEPTANCE_FAILED:
        return TodoProgressStageStatus.PENDING_ACTION
    raise ValueError(f"unknown Product runtime stage status: {status!r}")


def _local_stage_status(status: TodoStageStatus) -> TodoProgressStageStatus:
    if status is TodoStageStatus.NOT_STARTED:
        return TodoProgressStageStatus.NOT_STARTED
    if status is TodoStageStatus.IN_PROGRESS:
        return TodoProgressStageStatus.IN_PROGRESS
    if status is TodoStageStatus.BLOCKED:
        return TodoProgressStageStatus.PENDING_ACTION
    if status is TodoStageStatus.COMPLETED:
        return TodoProgressStageStatus.COMPLETED
    return TodoProgressStageStatus.UNKNOWN


def _safe_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:_MAX_SAFE_TEXT_LENGTH]


def _artifact_output(artifact: Any) -> TodoProgressOutput | None:
    name = _safe_text(getattr(artifact, "name", ""))
    kind = _safe_text(getattr(artifact, "type", "artifact"))
    if not name and not kind:
        return None
    content = getattr(artifact, "content", None)
    summary = ""
    if hasattr(content, "text"):
        summary = _safe_text(content.text)
    elif hasattr(content, "link"):
        summary = _safe_text(content.link)
    elif hasattr(content, "file_name"):
        summary = _safe_text(content.file_name)
    return TodoProgressOutput(
        artifact_id=None,
        kind=kind or "artifact",
        name=name or kind,
        summary=summary,
    )


def _stage_outputs(stage: StageRollout) -> tuple[TodoProgressOutput, ...]:
    outputs: list[TodoProgressOutput] = []
    for artifact in stage.artifacts:
        output = _artifact_output(artifact)
        if output is not None:
            outputs.append(output)
    return tuple(outputs)


def _plan_title(content: str) -> str:
    lines = (content or "").splitlines()
    first = lines[0] if lines else ""
    prefix = "方案标题："
    title = first[len(prefix) :] if first.startswith(prefix) else first
    return title.strip()[:200] or "未命名方案"


def _rollout_summaries(
    runtime: ProductRolloutSnapshot, selected_rollout_id: int
) -> tuple[TodoRolloutSummary, ...]:
    control = runtime.control or {}
    if control.get("strategy") != "parallel_best_of":
        # Serial adaptive iteration is one interactive execution, not a plan
        # batch; never expose its internal replanning JSON as product plans.
        return ()
    candidates = control.get("candidates")
    candidates = candidates if isinstance(candidates, list) else []
    ordinal = {
        item.get("rollout_id"): item.get("ordinal")
        for item in candidates
        if isinstance(item, dict) and type(item.get("rollout_id")) is int
    }
    digest = {
        item.get("rollout_id"): item.get("plan_digest")
        for item in candidates
        if isinstance(item, dict) and type(item.get("rollout_id")) is int
    }
    winner = control.get("winner")
    focus = control.get("focus")
    focus = focus if type(focus) is int else runtime.current_rollout_id
    summaries: list[TodoRolloutSummary] = []
    for index, rollout in enumerate(
        sorted(
            runtime.rollouts,
            key=lambda item: (ordinal.get(item.rollout_id, 10**9), item.rollout_id),
        )
    ):
        outputs: list[TodoProgressOutput] = []
        for stage in rollout.stages:
            outputs.extend(_stage_outputs(stage))
        try:
            status = map_product_stage_status(rollout.status)
        except ValueError:
            status = TodoProgressStageStatus.UNKNOWN
        summaries.append(
            TodoRolloutSummary(
                rollout_id=rollout.rollout_id,
                ordinal=ordinal.get(rollout.rollout_id, index + 1),
                title=_plan_title(rollout.content),
                status=status,
                is_focus=rollout.rollout_id == focus,
                is_winner=rollout.rollout_id == winner,
                selected=rollout.rollout_id == selected_rollout_id,
                plan_digest=(
                    digest.get(rollout.rollout_id)
                    if isinstance(digest.get(rollout.rollout_id), str)
                    else None
                ),
                outputs=tuple(outputs[:8]),
            )
        )
    return tuple(summaries)


class TodoProductProgressService(TodoProductProgressServiceProtocol):
    """Build the stage-first progress view while protecting the Product boundary."""

    @inject
    def __init__(
        self,
        todos: TodoServiceProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
    ) -> None:
        self._todos = todos
        self._bot_teams = bot_teams
        self._product_profiles = product_profiles
        self._projection = projection

    async def get_progress(
        self,
        *,
        todo_id: str,
        actor_id: str,
        expanded_stage_code: str | None = None,
        rollout_id: int | None = None,
        limit: int = _DEFAULT_MESSAGE_LIMIT,
    ) -> TodoProgress:
        normalized_todo_id = self._required_text(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        normalized_expanded_stage = self._optional_text(
            expanded_stage_code, "expanded_stage_code", 256
        )
        if type(limit) is not int or not 1 <= limit <= _MAX_MESSAGE_LIMIT:
            raise ValidationError("message limit must be an integer in 1..200")
        if rollout_id is not None and (type(rollout_id) is not int or rollout_id <= 0):
            raise ValidationError("rollout_id must be a positive integer")

        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=normalized_todo_id,
            actor_id=normalized_actor_id,
        )
        if todo.mode is TodoMode.PLATFORM_AUTO:
            from .todo_dsl_projection import dsl_progress

            context = ActorContext(
                PrincipalRef("human", normalized_actor_id), "todo_product"
            )
            with actor_context_scope(context):
                try:
                    raw = (
                        await self._product_profiles.query_collet_rollout(
                            todo.product_collet_id, False
                        )
                        if todo.product_collet_id
                        else []
                    )
                    return await dsl_progress(
                        todo,
                        raw,
                        normalized_expanded_stage,
                        self._product_profiles,
                        limit,
                    )
                except TodoNotFoundError:
                    raise
                except Exception:
                    return TodoProgress(
                        todo.todo_id,
                        todo.status,
                        TodoRuntimeKind.PRODUCT_COLLET,
                        True,
                        "product_progress_unavailable",
                        (),
                    )
        all_stages = await asyncio.to_thread(
            self._todos.list_stages,
            todo_id=normalized_todo_id,
            actor_id=normalized_actor_id,
        )
        stages = _visible_product_stages(all_stages)
        review_stages = tuple(
            stage for stage in all_stages if stage.stage_key.endswith("__approval")
        )
        if not stages and not todo.template_id and todo.bot_id:
            stages = (build_single_bot_stage(todo),)
        if normalized_expanded_stage is not None and not any(
            stage.stage_key == normalized_expanded_stage for stage in stages
        ):
            raise TodoNotFoundError(
                f"Todo stage not found: {normalized_expanded_stage}"
            )

        runtime_kind = self._runtime_kind(todo, normalized_actor_id)
        if runtime_kind is TodoRuntimeKind.LEGACY_CONTEXT:
            return self._legacy_progress(todo, stages)
        if runtime_kind is TodoRuntimeKind.PRODUCT_RUNTIME_PENDING:
            return self._skeleton(
                todo,
                stages,
                current=True,
                status=TodoProgressStageStatus.NOT_STARTED,
                runtime_kind=TodoRuntimeKind.PRODUCT_RUNTIME_PENDING,
            )
        if runtime_kind is TodoRuntimeKind.INVALID_BINDING:
            return self._skeleton(
                todo,
                stages,
                current=True,
                status=TodoProgressStageStatus.UNKNOWN,
                runtime_error_code="invalid_runtime_binding",
                runtime_kind=TodoRuntimeKind.INVALID_BINDING,
            )
        if todo.product_collet_id is None:
            return self._skeleton(
                todo,
                stages,
                current=True,
                status=TodoProgressStageStatus.UNKNOWN,
                runtime_error_code="product_collet_missing",
                runtime_kind=TodoRuntimeKind.INVALID_BINDING,
            )

        context = ActorContext(
            actor=PrincipalRef("human", normalized_actor_id),
            source="todo_product",
        )
        try:
            with actor_context_scope(context):
                raw_rollouts = await self._product_profiles.query_collet_rollout(
                    todo.product_collet_id,
                    False,
                )
            runtime = parse_product_rollouts(raw_rollouts)
            selected_rollout = (
                next(
                    (
                        rollout
                        for rollout in runtime.rollouts
                        if rollout.rollout_id == rollout_id
                    ),
                    None,
                )
                if rollout_id is not None
                else runtime.current
            )
            if selected_rollout is None:
                raise TodoNotFoundError(f"Todo rollout not found: {rollout_id}")
            parallel = (runtime.control or {}).get("strategy") == "parallel_best_of"
            projected = self._project_stages(
                stages,
                selected_rollout,
                review_stages,
                attempt_rollouts=(
                    (selected_rollout,) if parallel else runtime.rollouts
                ),
            )
        except TodoNotFoundError:
            raise
        except Exception:
            return self._skeleton(
                todo,
                stages,
                current=True,
                status=TodoProgressStageStatus.UNKNOWN,
                runtime_error_code="product_progress_unavailable",
                runtime_kind=TodoRuntimeKind.PRODUCT_COLLET,
            )

        actual_current_stage_code = _current_stage_code(projected)
        selected_stage_code = (
            normalized_expanded_stage
            if normalized_expanded_stage is not None
            else actual_current_stage_code
        )
        selected = None
        if selected_stage_code is not None:
            selected = next(
                (
                    stage
                    for stage in selected_rollout.stages
                    if stage.name == selected_stage_code
                ),
                None,
            )
        details_failure: str | None = None
        details_fetched = False
        if selected is not None:
            try:
                projected = await self._apply_projection_details(
                    projected,
                    selected_stage_code or "",
                    todo.todo_id,
                )
                details_fetched = True
            except Exception:
                details_failure = "product_stage_details_unavailable"
        projected = tuple(
            stage
            if stage.code != selected_stage_code
            else TodoStageProgress(
                **{
                    **stage.__dict__,
                    "details_loaded": details_fetched,
                }
            )
            for stage in projected
        )
        return TodoProgress(
            todo_id=todo.todo_id,
            status=todo.status,
            runtime_kind=runtime_kind,
            runtime_unavailable=False,
            runtime_error_code=details_failure,
            current_stage_code=actual_current_stage_code,
            rollout_revision=runtime.revision,
            stopped=runtime.stopped,
            rollouts=_rollout_summaries(runtime, selected_rollout.rollout_id),
            focus_rollout_id=runtime.current_rollout_id,
            selected_rollout_id=selected_rollout.rollout_id,
            stages=projected,
        )

    def _runtime_kind(self, todo: TodoRecord, actor_id: str) -> TodoRuntimeKind:
        if not todo.template_id or not todo.template_version_id:
            return resolve_todo_runtime_kind(todo, product_profile_id=None)
        detail = self._bot_teams.get_bot_team(
            bot_team_id=todo.template_id,
            actor_id=actor_id,
        )
        revision = next(
            (
                revision
                for revision in detail.revisions
                if revision.bot_team_revision_id == todo.template_version_id
            ),
            None,
        )
        if revision is None:
            return TodoRuntimeKind.INVALID_BINDING
        return resolve_todo_runtime_kind(
            todo, product_profile_id=revision.product_profile_id
        )

    def _legacy_progress(
        self, todo: TodoRecord, stages: tuple[TodoStageRecord, ...]
    ) -> TodoProgress:
        projected = tuple(
            TodoStageProgress(
                stage_instance_id=stage.stage_instance_id,
                code=stage.stage_key,
                name=stage.stage_name,
                order=stage.stage_order,
                kind=stage.stage_kind,
                status=_local_stage_status(stage.status),
                owner_user_id=stage.owner_user_id,
                owner_user_name=stage.owner_user_name,
                executor_subject_id=stage.executor_subject_id,
                executor_subject_name=stage.executor_subject_name,
                summary=stage.purpose,
                current_step=stage.requested_action,
                blocker=(
                    TodoProgressBlocker(
                        reason=stage.state_reason,
                        requested_action=stage.requested_action,
                        error_code=None,
                    )
                    if stage.pending_action_kind is not None
                    else None
                ),
                updated_at=stage.updated_at.isoformat(),
            )
            for stage in stages
        )
        return TodoProgress(
            todo_id=todo.todo_id,
            status=todo.status,
            runtime_kind=TodoRuntimeKind.LEGACY_CONTEXT,
            runtime_unavailable=False,
            runtime_error_code=None,
            current_stage_code=_current_stage_code(projected),
            stages=projected,
        )

    def _skeleton(
        self,
        todo: TodoRecord,
        stages: tuple[TodoStageRecord, ...],
        *,
        current: bool,
        status: TodoProgressStageStatus,
        runtime_error_code: str | None = None,
        runtime_kind: TodoRuntimeKind | None = None,
    ) -> TodoProgress:
        projected = self._base_stages(stages, status)
        return TodoProgress(
            todo_id=todo.todo_id,
            status=todo.status,
            runtime_kind=runtime_kind or TodoRuntimeKind.LEGACY_CONTEXT,
            runtime_unavailable=bool(runtime_error_code),
            runtime_error_code=runtime_error_code,
            current_stage_code=_current_stage_code(projected) if current else None,
            stages=projected,
        )

    @staticmethod
    def _base_stages(
        stages: tuple[TodoStageRecord, ...], status: TodoProgressStageStatus
    ) -> tuple[TodoStageProgress, ...]:
        return tuple(
            TodoStageProgress(
                stage_instance_id=stage.stage_instance_id,
                code=stage.stage_key,
                name=stage.stage_name,
                order=stage.stage_order,
                kind=stage.stage_kind,
                status=status,
                owner_user_id=stage.owner_user_id,
                owner_user_name=stage.owner_user_name,
                executor_subject_id=stage.executor_subject_id,
                executor_subject_name=stage.executor_subject_name,
                summary=stage.purpose,
                current_step=None,
            )
            for stage in stages
        )

    @staticmethod
    def _project_stages(
        stages: tuple[TodoStageRecord, ...],
        rollout: ColletRollout,
        review_stages: tuple[TodoStageRecord, ...] = (),
        *,
        attempt_rollouts: tuple[ColletRollout, ...] = (),
    ) -> tuple[TodoStageProgress, ...]:
        current_by_code: dict[str, StageRollout] = {
            stage.name: stage for stage in rollout.stages
        }
        attempt_counts: dict[str, int] = {}
        for attempt_rollout in attempt_rollouts or (rollout,):
            for stage in attempt_rollout.stages:
                attempt_counts[stage.name] = attempt_counts.get(stage.name, 0) + 1

        review_stage_instances = {
            stage.stage_key.removesuffix("__approval"): stage.stage_instance_id
            for stage in review_stages
        }
        projected: list[TodoStageProgress] = []
        for stage in stages:
            runtime_stage = current_by_code.get(stage.stage_key)
            if runtime_stage is None:
                status = TodoProgressStageStatus.UNKNOWN
                summary = stage.purpose
            else:
                try:
                    status = map_product_stage_status(runtime_stage.status)
                except ValueError:
                    status = TodoProgressStageStatus.UNKNOWN
                summary = (
                    _safe_text(runtime_stage.error_msg)
                    or f"阶段状态：{runtime_stage.status.value}"
                )
            review_ready = (
                runtime_stage is not None
                and stage.stage_key in review_stage_instances
                and runtime_stage.status is StatusEnum.RUN_FINISHED
            )
            projected.append(
                TodoStageProgress(
                    stage_instance_id=stage.stage_instance_id,
                    code=stage.stage_key,
                    name=stage.stage_name,
                    order=stage.stage_order,
                    kind=stage.stage_kind,
                    status=status,
                    owner_user_id=stage.owner_user_id,
                    owner_user_name=stage.owner_user_name,
                    executor_subject_id=stage.executor_subject_id,
                    executor_subject_name=stage.executor_subject_name,
                    summary=summary,
                    current_step=None,
                    outputs=(
                        _stage_outputs(runtime_stage)
                        if runtime_stage is not None
                        else ()
                    ),
                    blocker=(
                        TodoProgressBlocker(
                            reason=_safe_text(runtime_stage.error_msg) or None,
                            requested_action=(
                                "请查看运行失败原因并决定重试或调整"
                                if status is TodoProgressStageStatus.INTERRUPTED
                                else None
                            ),
                            error_code=_safe_text(runtime_stage.error_msg) or None,
                        )
                        if runtime_stage is not None
                        and status
                        in {
                            TodoProgressStageStatus.INTERRUPTED,
                            TodoProgressStageStatus.PENDING_ACTION,
                            TodoProgressStageStatus.REVIEWING,
                        }
                        else None
                    ),
                    attempt_count=attempt_counts.get(stage.stage_key, 0),
                    updated_at=(
                        runtime_stage.updated_at
                        if runtime_stage is not None and runtime_stage.updated_at
                        else stage.updated_at.isoformat()
                    ),
                    stage_rollout_id=(
                        runtime_stage.stage_rollout_id
                        if runtime_stage is not None
                        else None
                    ),
                    session_id=(
                        _safe_text(runtime_stage.session_id) or None
                        if runtime_stage is not None
                        else None
                    ),
                    review_required=stage.stage_key in review_stage_instances,
                    review_stage_instance_id=(
                        review_stage_instances[stage.stage_key]
                        if review_ready
                        else None
                    ),
                )
            )
        return tuple(projected)

    async def _apply_projection_details(
        self,
        stages: tuple[TodoStageProgress, ...],
        stage_code: str,
        todo_id: str,
    ) -> tuple[TodoStageProgress, ...]:
        projected_stage = next(
            (stage for stage in stages if stage.code == stage_code),
            None,
        )
        persisted_steps: tuple[TodoProgressStep, ...] = ()
        cursor = None
        if projected_stage is not None:
            stage_rollout_id = projected_stage.stage_rollout_id
            if stage_rollout_id is not None:
                rows, cursor = await asyncio.gather(
                    asyncio.to_thread(
                        self._projection.list_steps,
                        todo_id=todo_id,
                        stage_rollout_id=stage_rollout_id,
                    ),
                    asyncio.to_thread(
                        self._projection.get_cursor,
                        todo_id=todo_id,
                        stage_rollout_id=stage_rollout_id,
                    ),
                )
                visible_rows = visible_projection_steps(rows)
                persisted_steps = tuple(
                    _projected_step(record)
                    for record in visible_rows
                    if record.stage_code == stage_code
                )
                if cursor is not None and cursor.stage_code != stage_code:
                    cursor = None
        projected = []
        for stage in stages:
            if stage.code == stage_code:
                current_step = (
                    _safe_text(cursor.previous_ongoing) or None
                    if cursor is not None
                    and stage.status is TodoProgressStageStatus.IN_PROGRESS
                    else None
                )
                summary = persisted_steps[-1].name if persisted_steps else stage.summary
                projected.append(
                    TodoStageProgress(
                        **{
                            **stage.__dict__,
                            "summary": summary,
                            "current_step": current_step,
                            "steps": persisted_steps,
                            "updated_at": (
                                cursor.last_seen_at.isoformat()
                                if cursor is not None
                                and stage.status is TodoProgressStageStatus.IN_PROGRESS
                                else stage.updated_at
                            ),
                        }
                    )
                )
            else:
                projected.append(stage)
        return tuple(projected)

    @staticmethod
    def _required_text(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            raise ValidationError(f"{field} must not be empty")
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized

    @staticmethod
    def _optional_text(value: object, field: str, max_length: int) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        if len(normalized) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return normalized


def _projected_step(
    record: TodoProgressProjectionStepRecord,
) -> TodoProgressStep:
    return TodoProgressStep(
        step_id=record.progress_step_id,
        name=record.title,
        detail=_projected_step_detail(record),
        occurred_at=record.occurred_at,
    )


def _projected_step_detail(record: TodoProgressProjectionStepRecord) -> str:
    """Hide only the known legacy title/ongoing duplication from v1 rows."""
    title = record.title.strip()
    detail = record.detail.strip()
    if not title or not detail.startswith(title):
        return record.detail
    remainder = detail[len(title) :].lstrip("\r\n")
    if not remainder or remainder.startswith("当前正在进行："):
        return ""
    return record.detail


def _visible_product_stages(
    stages: tuple[TodoStageRecord, ...],
) -> tuple[TodoStageRecord, ...]:
    """Keep Bot-team nodes as the user-visible progress skeleton."""

    # A Bot-team revision represents a human approval as a hidden auxiliary
    # stage. Product Runtime and the progress contract expose only the user's
    # configured nodes (for example, requirement analysis and code development).
    return tuple(
        stage for stage in stages if not stage.stage_key.endswith("__approval")
    )


def _current_stage_code(stages: tuple[TodoStageProgress, ...]) -> str | None:
    for stage in stages:
        if stage.status not in {
            TodoProgressStageStatus.COMPLETED,
            TodoProgressStageStatus.CANCELLED,
        }:
            return stage.code
    return None
