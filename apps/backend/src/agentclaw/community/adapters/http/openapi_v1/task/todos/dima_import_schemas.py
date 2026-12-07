"""HTTP schemas for independent Dima work-item batch imports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.core.task.todos.models import (
    MAX_DESCRIPTION_LENGTH,
    MAX_TITLE_LENGTH,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoDimaImportResult,
)
from agentclaw.community.core.task.todos.todo_import_models import (
    TodoImportAuditRecord,
)

from .schemas import (
    CreateTodoExecutorRequest,
    CreateTodoOwnerRequest,
    CreateTodoSourceRequest,
)


class TodoDimaImportItemRequest(BaseModel):
    """One independently imported Dima work item."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=MAX_TITLE_LENGTH,
        description="Todo title normalized from this Dima work item.",
    )
    description: str = Field(
        max_length=MAX_DESCRIPTION_LENGTH,
        description="Todo objective derived from this Dima work item.",
    )
    source: CreateTodoSourceRequest = Field(
        description="Stable Dima identity for this item.",
    )


class ImportDimaTodosRequest(BaseModel):
    """Import at most twenty Dima work items as independent product Todos."""

    model_config = ConfigDict(extra="forbid")

    space_id: int = Field(gt=0, description="Target Product Space.")
    executor: CreateTodoExecutorRequest = Field(
        description="Single Bot or frozen Bot-team revision for every item.",
    )
    owner: CreateTodoOwnerRequest = Field(
        description="Human responsible for all Todos in this batch.",
    )
    items: list[TodoDimaImportItemRequest] = Field(
        min_length=1,
        max_length=20,
        description="One to twenty Dima work items; each result is independent.",
    )


class ImportDimaTodosResultResponse(BaseModel):
    """One independently committed Dima import outcome."""

    source_work_item_id: str = Field(description="Stable Dima work-item identifier.")
    status: Literal["imported", "duplicate", "failed"] = Field(
        description="Per-item outcome; batch success never changes this field."
    )
    todo_id: str | None = Field(
        default=None,
        description="Existing Todo ID when it was imported or already bound to source.",
    )
    product_runtime_status: Literal[
        "ready",
        "retryable_failure",
        "not_applicable",
        "binding_conflict",
        "invalid_binding",
    ] = Field(description="Dynamic Product runtime binding result.")
    error_code: str | None = Field(
        default=None,
        description="Stable machine-readable error code when status is failed.",
    )
    retryable: bool = Field(
        default=False,
        description="Whether retrying the same source item can productively continue.",
    )

    @classmethod
    def from_record(
        cls, record: TodoDimaImportResult
    ) -> "ImportDimaTodosResultResponse":
        return cls(
            source_work_item_id=record.source_work_item_id,
            status=record.status.value,
            todo_id=record.todo_id,
            product_runtime_status=record.product_runtime_status.value,
            error_code=record.error_code,
            retryable=record.retryable,
        )


class ImportDimaTodosResponse(BaseModel):
    """Per-item Dima import results in request order."""

    items: list[ImportDimaTodosResultResponse] = Field(
        description="Independent outcomes, one for each requested Dima work item."
    )

    @classmethod
    def from_records(
        cls, records: tuple[TodoDimaImportResult, ...]
    ) -> "ImportDimaTodosResponse":
        return cls(
            items=[
                ImportDimaTodosResultResponse.from_record(record) for record in records
            ]
        )


class TodoImportAuditResponse(BaseModel):
    """One queryable unified-import audit event."""

    audit_id: str = Field(description="Stable import-audit identifier.")
    todo_id: str = Field(
        description="Bound Todo identifier; empty for a failed attempt before binding."
    )
    space_id: int = Field(description="Product Space that owns this import.")
    source_type: str = Field(description="External source type, for example dima.")
    source_container_id: str = Field(
        description="External workspace or project identifier."
    )
    source_item_id: str = Field(description="External work-item identifier.")
    trigger_type: str = Field(description="Import trigger: manual or auto.")
    imported_by: str = Field(
        description="Actual trigger identity; automatic imports use a system identity."
    )
    trigger_rule_id: str | None = Field(
        default=None,
        description="Automatic import rule identifier when trigger_type is auto.",
    )
    action: str = Field(
        description="Import outcome: created, updated, unchanged, or failed."
    )
    detail: str = Field(description="Action summary or failure reason.")
    created_at: str = Field(description="ISO-8601 time when the audit row was written.")

    @classmethod
    def from_record(cls, record: TodoImportAuditRecord) -> "TodoImportAuditResponse":
        return cls(
            audit_id=record.audit_id,
            todo_id=record.todo_id,
            space_id=record.space_id,
            source_type=record.source_type,
            source_container_id=record.source_container_id,
            source_item_id=record.source_item_id,
            trigger_type=record.trigger_type,
            imported_by=record.imported_by,
            trigger_rule_id=record.trigger_rule_id,
            action=record.action,
            detail=record.detail,
            created_at=record.created_at.isoformat(),
        )
