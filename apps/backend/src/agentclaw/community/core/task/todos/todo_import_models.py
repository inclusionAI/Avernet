"""Unified Dima import contracts shared by manual and automatic triggers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from agentclaw.community.core.task.todos.product_creation_models import (
    TodoOwnerInput,
)
from agentclaw.community.core.task.todos.source_models import TodoSourceInput

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.models import TodoRecord

MAX_IMPORT_DETAIL_LENGTH = 4_000

TodoImportTriggerType = Literal["manual", "auto"]

SYSTEM_AUTO_IMPORT_ACTOR = "system:auto_import"


class TodoImportAction(StrEnum):
    """The single set of outcomes produced by the unified import service."""

    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    FAILED = "failed"


@dataclass(frozen=True)
class TodoImportTriggerContext:
    """Why one import ran and who actually triggered it."""

    trigger_type: TodoImportTriggerType
    imported_by: str
    trigger_rule_id: str | None = None


@dataclass(frozen=True)
class TodoImportSnapshot:
    """One normalized Dima work item plus its stable source identity."""

    title: str
    description: str
    source: TodoSourceInput


@dataclass(frozen=True)
class TodoImportAuditInput:
    """Audit facts written in the same transaction as the Todo mutation."""

    trigger: TodoImportTriggerContext
    action: TodoImportAction
    detail: str = ""


@dataclass(frozen=True)
class TodoImportOutcome:
    """The resulting Todo and the action the unified import performed."""

    todo: TodoRecord
    action: TodoImportAction


@dataclass(frozen=True)
class TodoImportAuditRecord:
    """One queryable import audit row."""

    audit_id: str
    todo_id: str
    space_id: int
    source_type: str
    source_container_id: str
    source_item_id: str
    trigger_type: str
    imported_by: str
    trigger_rule_id: str | None
    action: str
    detail: str
    created_at: datetime


@dataclass(frozen=True)
class MappedTodoImport:
    """One snapshot after the shared field-mapping rules have been applied."""

    title: str
    description: str
    owner: TodoOwnerInput
    source: TodoSourceInput
    source_owner_id: str
    source_owner_name: str


def map_todo_import_snapshot(
    snapshot: TodoImportSnapshot,
    *,
    fallback_owner: TodoOwnerInput,
) -> MappedTodoImport:
    """Apply the one owner/content mapping used by both import triggers.

    The source owner is the Dima processor identity carried in the normalized
    snapshot metadata. Later requirements own the richer mapping policy; this
    requirement only guarantees that both triggers enter through this function.
    """

    source_owner_id = (snapshot.source.metadata.get("processor_id") or "").strip()
    source_owner_name = (snapshot.source.metadata.get("processor_name") or "").strip()
    if source_owner_id:
        owner = TodoOwnerInput(
            user_id=source_owner_id,
            user_name=source_owner_name or source_owner_id,
        )
    else:
        owner = fallback_owner
        source_owner_id = fallback_owner.user_id
        source_owner_name = fallback_owner.user_name
    return MappedTodoImport(
        title=snapshot.title,
        description=snapshot.description,
        owner=owner,
        source=snapshot.source,
        source_owner_id=source_owner_id,
        source_owner_name=source_owner_name,
    )


__all__ = [
    "MAX_IMPORT_DETAIL_LENGTH",
    "MappedTodoImport",
    "SYSTEM_AUTO_IMPORT_ACTOR",
    "TodoImportAction",
    "TodoImportAuditInput",
    "TodoImportAuditRecord",
    "TodoImportOutcome",
    "TodoImportSnapshot",
    "TodoImportTriggerContext",
    "TodoImportTriggerType",
    "map_todo_import_snapshot",
]
