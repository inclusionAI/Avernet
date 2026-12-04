"""Read contract for the unified Dima import audit trail."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.todo_import_models import (
    TodoImportAuditRecord,
    TodoImportTriggerType,
)


@runtime_checkable
class TodoImportAuditQueryServiceProtocol(Protocol):
    @abstractmethod
    def list_audits(
        self,
        *,
        actor_id: str,
        space_id: int,
        source_item_id: str | None = None,
        trigger_type: TodoImportTriggerType | None = None,
        imported_by: str | None = None,
        limit: int = 100,
    ) -> tuple[TodoImportAuditRecord, ...]: ...
