"""Unified Dima import trigger, audit and outcome models.

Manual and automatic imports differ only in :class:`TodoImportTriggerContext`.
Everything else -- source snapshot mapping, idempotency, refresh rules and the
audit trail -- is owned by the same import path.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from agentclaw.community.core.task.todos.product_creation_models import TodoOwnerInput
from agentclaw.community.core.task.todos.source_models import TodoSourceInput

MAX_TODO_IMPORT_ERROR_DETAIL_LENGTH = 2_000


class TodoImportTriggerType(StrEnum):
    """Only difference between the manual and automatic import entries."""

    MANUAL = "manual"
    AUTO = "auto"


class TodoImportOutcome(StrEnum):
    """Per-attempt outcome persisted in the append-only import audit."""

    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    FAILED = "failed"


@dataclass(frozen=True)
class TodoImportTriggerContext:
    """Who triggered one import and why the caller is allowed to import.

    ``imported_by`` is the actual operator (a Human for manual imports, the
    rule owner/system identity for automatic scans). It never becomes the Todo
    owner by itself; owner mapping reads the Dima snapshot first.
    """

    trigger_type: TodoImportTriggerType
    imported_by: str
    rule_id: str | None = None
    trace_id: str | None = None
    triggered_at: datetime | None = None


@dataclass(frozen=True)
class TodoImportAuditInput:
    """Audit facts written in the same transaction as the Todo mutation."""

    audit_id: str
    trigger_type: TodoImportTriggerType
    imported_by: str
    outcome: TodoImportOutcome
    source_container_id: str
    source_item_id: str
    source_owner_id: str = ""
    source_owner_name: str = ""
    todo_owner_id: str = ""
    todo_owner_name: str = ""
    source_status: str | None = None
    platform_status: str | None = None
    priority: str | None = None
    rule_id: str | None = None
    trace_id: str | None = None
    triggered_at: datetime | None = None
    error_code: str | None = None
    error_detail: str = ""


@dataclass(frozen=True)
class TodoImportAuditRecord:
    """One append-only import attempt returned to product callers."""

    audit_id: str
    todo_id: str | None
    space_id: int
    source_type: str
    source_container_id: str
    source_item_id: str
    trigger_type: TodoImportTriggerType
    imported_by: str
    source_owner_id: str
    source_owner_name: str
    todo_owner_id: str
    todo_owner_name: str
    source_status: str | None
    platform_status: str | None
    priority: str | None
    rule_id: str | None
    trace_id: str | None
    triggered_at: datetime | None
    outcome: TodoImportOutcome
    error_code: str | None
    error_detail: str
    created_at: datetime


@dataclass(frozen=True)
class TodoImportSnapshot:
    """Normalized Dima facts consumed by the unified import service."""

    title: str
    description: str
    source: TodoSourceInput


@dataclass(frozen=True)
class TodoImportResolution:
    """Resolved business inputs derived once and reused by both entries."""

    owner: TodoOwnerInput
    source: TodoSourceInput
    source_owner_id: str
    source_owner_name: str
