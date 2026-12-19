"""Transport-neutral product inputs for creating Todos with an executor."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING
import yaml

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.models import TodoMode
from agentclaw.community.core.task.todos.stage_models import (
    TodoStageRecord,
    TodoStageStatus,
)

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.models import TodoRecord
    from agentclaw.community.core.task.todos.source_models import TodoSourceInput


class TodoExecutorKind(StrEnum):
    """Product executor variants supported by Todo creation."""

    BOT = "bot"
    BOT_TEAM = "bot_team"


@dataclass(frozen=True)
class TodoExecutorSelection:
    """Selected Bot or immutable Bot-team revision for one Todo."""

    type: TodoExecutorKind
    id: str
    revision_id: str | None = None


@dataclass(frozen=True)
class TodoOwnerInput:
    """Human responsible for the Todo and its planned approval stages."""

    user_id: str
    user_name: str


@dataclass(frozen=True)
class TodoSingleBotProductProfileSpec:
    """One-Todo ProductProfile projection for a direct Bot executor."""

    name: str
    stages: str


def build_single_bot_product_profile_spec(
    todo: TodoRecord,
) -> TodoSingleBotProductProfileSpec:
    """Build a stable one-stage runtime graph from a direct-Bot Todo."""

    if not todo.bot_id.strip():
        raise ValidationError("bot_id must not be empty")
    name = f"todo_single_bot:{todo.todo_id}"
    stages = yaml.safe_dump(
        {
            "stages": [
                {
                    "name": "execute",
                    "candidates": [
                        {
                            "type": "bot",
                            "uuid": todo.bot_id,
                        }
                    ],
                    "depends_on": [],
                    "acceptance": [
                        {
                            "condition": "任务完成",
                        }
                    ],
                }
            ]
        },
        sort_keys=False,
        allow_unicode=True,
    )
    return TodoSingleBotProductProfileSpec(name=name, stages=stages)


def build_single_bot_stage(todo: TodoRecord) -> TodoStageRecord:
    """Build the in-memory stage snapshot used by the direct-Bot runtime."""

    if not todo.bot_id.strip():
        raise ValidationError("bot_id must not be empty")
    return TodoStageRecord(
        stage_instance_id=f"todo_stage_{todo.todo_id}",
        todo_id=todo.todo_id,
        template_version_id="",
        stage_key="execute",
        stage_order=0,
        stage_name="执行",
        purpose=todo.title,
        stage_kind="bot",
        executor_binding_key=None,
        executor_subject_type="bot",
        executor_subject_id=todo.bot_id,
        executor_subject_name=todo.bot_name,
        owner_binding_key=None,
        owner_user_id=todo.owner_id or todo.created_by,
        owner_user_name=todo.owner_name or todo.created_by,
        completion_gate_json='{"required_artifacts":[]}',
        status=TodoStageStatus.NOT_STARTED,
        collab_context_id=None,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=None,
        completed_at=None,
        created_at=todo.created_at,
        updated_at=todo.updated_at,
    )


class TodoRuntimeKind(StrEnum):
    """The single runtime routing decision for one persisted Todo."""

    PRODUCT_COLLET = "product_collet"
    PRODUCT_RUNTIME_PENDING = "product_runtime_pending"
    LEGACY_CONTEXT = "legacy_context"
    INVALID_BINDING = "invalid_binding"


class TodoProductColletStatus(StrEnum):
    """Dynamic product-runtime binding status; not a seventh Todo state."""

    READY = "ready"
    RETRYABLE_FAILURE = "retryable_failure"
    NOT_APPLICABLE = "not_applicable"
    BINDING_CONFLICT = "binding_conflict"
    INVALID_BINDING = "invalid_binding"


@dataclass(frozen=True)
class EnsureProductColletResult:
    """One product Collet compensation result and the resulting Todo view."""

    status: TodoProductColletStatus
    todo: TodoRecord
    error_code: str | None = None


def resolve_todo_runtime_kind(
    todo: TodoRecord,
    *,
    product_profile_id: int | None,
) -> TodoRuntimeKind:
    """Resolve runtime routing from only authoritative persisted bindings."""

    if product_profile_id is None:
        if todo.product_collet_id is not None:
            return TodoRuntimeKind.PRODUCT_COLLET
        if todo.collab_context_id is not None:
            return TodoRuntimeKind.LEGACY_CONTEXT
        if todo.bot_id.strip() or todo.mode is TodoMode.PLATFORM_AUTO:
            return TodoRuntimeKind.PRODUCT_RUNTIME_PENDING
        return TodoRuntimeKind.INVALID_BINDING

    if todo.product_collet_id is not None:
        return TodoRuntimeKind.PRODUCT_COLLET
    if todo.collab_context_id is not None:
        return TodoRuntimeKind.INVALID_BINDING
    return TodoRuntimeKind.PRODUCT_RUNTIME_PENDING


def build_product_collet_content(
    *,
    todo: TodoRecord,
) -> str:
    """Build the minimal task instruction for Product Runtime input."""

    content = f"标题：{todo.title}\n正文：{todo.description}"
    if todo.source_type == "dima" and todo.source_url:
        content += f"\nDima URL：{todo.source_url}"
    return content


MAX_DIMA_IMPORT_BATCH_SIZE = 20


class TodoDimaImportStatus(StrEnum):
    """One independently committed result for a Dima batch item."""

    IMPORTED = "imported"
    DUPLICATE = "duplicate"
    FAILED = "failed"


@dataclass(frozen=True)
class TodoDimaImportItem:
    """Local product facts for one imported Dima work item."""

    title: str
    description: str
    source: TodoSourceInput


@dataclass(frozen=True)
class TodoDimaImportResult:
    """One stable per-item result; batch success never hides item failure."""

    source_work_item_id: str
    status: TodoDimaImportStatus
    todo_id: str | None
    product_runtime_status: TodoProductColletStatus
    error_code: str | None = None
    retryable: bool = False
