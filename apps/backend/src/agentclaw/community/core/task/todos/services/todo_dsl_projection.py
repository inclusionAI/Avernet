"""Project the single public Product rollout view for platform-auto Todos."""

from dataclasses import replace

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.todos.errors import TodoNotFoundError
from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import TodoRuntimeKind
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgress,
    TodoStageProgress,
    TodoProgressStageStatus as S,
    TodoProgressBlocker,
    TodoProgressStep,
    TodoProgressOutput,
)

STATUS = {
    StatusEnum.CREATE: S.NOT_STARTED,
    StatusEnum.RUNNING: S.IN_PROGRESS,
    StatusEnum.RUN_FINISHED: S.PENDING_ACTION,
    StatusEnum.REVIEWING: S.REVIEWING,
    StatusEnum.RUN_BLOCKED: S.PENDING_ACTION,
    StatusEnum.RUN_FAILED: S.INTERRUPTED,
    StatusEnum.ACCEPTANCE_SUCCEED: S.COMPLETED,
    StatusEnum.ACCEPTANCE_FAILED: S.PENDING_ACTION,
}


def dsl_heads(raw):
    if not isinstance(raw, list) or any(type(v) is not ColletRollout for v in raw):
        raise ValueError("Todo platform_auto requires Product rollout facts")
    # query_collet_rollout(False) already returns one head per DSL root.
    return list(raw)


def _stage_outputs(stage: StageRollout) -> tuple[TodoProgressOutput, ...]:
    outputs = []
    for artifact in stage.artifacts:
        content = getattr(artifact, "content", None)
        summary = ""
        if hasattr(content, "text"):
            summary = content.text
        elif hasattr(content, "link"):
            summary = content.link
        elif hasattr(content, "file_name"):
            summary = content.file_name
        outputs.append(
            TodoProgressOutput(
                None,
                str(getattr(artifact, "type", "artifact")),
                str(getattr(artifact, "name", "")) or "产物",
                summary,
            )
        )
    return tuple(outputs)


def dsl_todo_status(raw):
    heads = dsl_heads(raw)
    if not heads:
        return None  # pending decision is not execution completion
    statuses = {head.status for head in heads}
    if statuses == {StatusEnum.ACCEPTANCE_SUCCEED}:
        return TodoStatus.COMPLETED
    if raw.stopped and statuses <= {StatusEnum.ACCEPTANCE_FAILED}:
        return TodoStatus.CANCELLED
    stages = [stage for head in heads for stage in head.stages]
    if any(
        stage.status in {StatusEnum.REVIEWING, StatusEnum.RUN_BLOCKED}
        for stage in stages
    ):
        return TodoStatus.PENDING_ACTION
    if statuses <= {
        StatusEnum.ACCEPTANCE_SUCCEED,
        StatusEnum.RUN_FAILED,
        StatusEnum.ACCEPTANCE_FAILED,
    }:
        return TodoStatus.INTERRUPTED
    return TodoStatus.IN_PROGRESS


async def dsl_progress(todo, raw, expanded_code, products, limit):
    heads = dsl_heads(raw)
    projected, selected = [], None
    for head in heads:
        for stage in head.stages:
            code = f"dsl:{stage.stage_rollout_id}"
            item = TodoStageProgress(
                stage_instance_id=code,
                code=code,
                name=stage.name,
                order=len(projected),
                kind=stage.assignee_type,
                status=STATUS.get(stage.status),
                owner_user_id=todo.owner_id,
                owner_user_name=todo.owner_name,
                executor_subject_id=stage.assignee_uuid,
                executor_subject_name=stage.assignee_uuid,
                summary=stage.input,
                current_step=None,
                outputs=_stage_outputs(stage),
                stage_rollout_id=stage.stage_rollout_id,
                attempt_count=0,
                blocker=TodoProgressBlocker(
                    stage.error_msg or "等待人工审核或依赖恢复", None, None
                )
                if stage.status is StatusEnum.REVIEWING
                else TodoProgressBlocker(
                    stage.error_msg or "Worker 上报任务无法继续，等待处理", None, None
                )
                if stage.status is StatusEnum.RUN_BLOCKED
                else None,
            )
            projected.append(item)
            if expanded_code == code:
                selected = item
    if expanded_code and selected is None:
        raise TodoNotFoundError(f"Todo stage not found: {expanded_code}")
    current = next(
        (
            s.code
            for s in projected
            if s.status in {S.IN_PROGRESS, S.PENDING_ACTION, S.REVIEWING}
        ),
        None,
    )
    selected = selected or next((s for s in projected if s.code == current), None)
    error = None
    if selected is not None:
        try:
            details = await products.query_stage_rollout_details(
                selected.stage_rollout_id, limit=limit
            )
            steps = []
            for session_index, session in enumerate(details.sessions):
                for index, message in enumerate(session.get("messages", [])):
                    if type(message) is not dict:
                        continue
                    content = message.get("content", message.get("text", ""))
                    if type(content) is str and content.strip():
                        steps.append(
                            TodoProgressStep(
                                f"{selected.code}:{session_index}:{index}",
                                "执行消息",
                                S.COMPLETED,
                                content[:4000],
                            )
                        )
            projected = [
                replace(s, steps=tuple(steps), details_loaded=True)
                if s.code == selected.code
                else s
                for s in projected
            ]
        except Exception:
            error = "product_stage_details_unavailable"
    return TodoProgress(
        todo.todo_id,
        todo.status,
        TodoRuntimeKind.PRODUCT_COLLET
        if heads
        else TodoRuntimeKind.PRODUCT_RUNTIME_PENDING,
        False,
        error,
        tuple(projected),
        current,
        getattr(raw, "revision", None),
        getattr(raw, "stopped", False),
    )
