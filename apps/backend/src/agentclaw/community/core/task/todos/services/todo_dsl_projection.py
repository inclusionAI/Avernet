"""Todo projections of DSL multi-root facts; never synthesize a legacy focus."""

from dataclasses import replace

from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.views import (
    CollaborationRollout,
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
    "CREATED": S.NOT_STARTED,
    "RUNNING": S.IN_PROGRESS,
    "SUCCEEDED": S.COMPLETED,
    "FAILED": S.INTERRUPTED,
    "CANCELLED": S.CANCELLED,
    "SUPERSEDED": S.CANCELLED,
    "BLOCKED": S.PENDING_ACTION,
    "AWAITING_REVIEW": S.REVIEWING,
}


def dsl_heads(raw):
    if not isinstance(raw, list) or any(
        not isinstance(v, CollaborationRollout) for v in raw
    ):
        raise ValueError("Todo platform_auto requires DSL rollout facts")
    values = [v.to_dict() for v in raw]
    predecessors = {
        v["predecessor_id"] for v in values if v["predecessor_id"] is not None
    }
    return [v for v in values if v["id"] not in predecessors]


def dsl_todo_status(raw):
    heads = dsl_heads(raw)
    if not heads:
        return None  # pending decision is not execution completion
    statuses = {h["status"] for h in heads}
    if statuses == {"SUCCEEDED"}:
        return TodoStatus.COMPLETED
    if statuses <= {"CANCELLED", "SUPERSEDED"}:
        return TodoStatus.CANCELLED
    stages = [s for h in heads for s in h["stages"]]
    if any(s["status"] in {"AWAITING_REVIEW", "BLOCKED"} for s in stages):
        return TodoStatus.PENDING_ACTION
    if statuses <= {"SUCCEEDED", "FAILED", "CANCELLED", "SUPERSEDED"}:
        return TodoStatus.INTERRUPTED
    if "BLOCKED" in statuses:
        return TodoStatus.INTERRUPTED
    return TodoStatus.IN_PROGRESS


async def dsl_progress(todo, raw, expanded_code, products, limit):
    heads = dsl_heads(raw)
    projected, selected = [], None
    for head in heads:
        for stage in head["stages"]:
            task = stage["task"]
            code = f"dsl:{stage['id']}"
            spec = task["spec"]
            participants = spec.get("participants", [])
            outputs = tuple(
                TodoProgressOutput(
                    str(a.get("artifact_id", "")) or None,
                    str(a.get("type", "artifact")),
                    str(a.get("name", "产物")),
                    "",
                )
                for a in task.get("artifacts", [])
                if type(a) is dict
            )
            item = TodoStageProgress(
                stage_instance_id=code,
                code=code,
                name=stage["name"],
                order=len(projected),
                kind=spec["stage_mode"],
                status=STATUS[stage["status"]],
                owner_user_id=todo.owner_id,
                owner_user_name=todo.owner_name,
                executor_subject_id=", ".join(participants),
                executor_subject_name=", ".join(participants),
                summary=spec["objective"],
                current_step=None,
                outputs=outputs,
                stage_rollout_id=stage["id"],
                attempt_count=len(stage.get("attempts", [])),
                blocker=TodoProgressBlocker("等待人工审核或依赖恢复", None, None)
                if stage["status"] in {"AWAITING_REVIEW", "BLOCKED"}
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
