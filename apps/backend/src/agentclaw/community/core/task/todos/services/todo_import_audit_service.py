"""Query the append-only audit trail written by the unified import service."""

from __future__ import annotations

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.import_audit_query_protocol import (
    TodoImportAuditQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.models import MAX_ACTOR_ID_LENGTH
from agentclaw.community.core.task.todos.source_models import (
    MAX_TODO_SOURCE_ITEM_ID_LENGTH,
)
from agentclaw.community.core.task.todos.todo_import_models import (
    TodoImportAuditRecord,
    TodoImportTriggerType,
)


class TodoImportAuditQueryService(TodoImportAuditQueryServiceProtocol):
    """Expose one space's import audits without leaking other tenants/spaces."""

    @inject
    def __init__(
        self,
        repository: TodoRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> None:
        self._repository = repository
        self._space_access = space_access

    def list_audits(
        self,
        *,
        actor_id: str,
        space_id: int,
        source_item_id: str | None = None,
        trigger_type: TodoImportTriggerType | None = None,
        imported_by: str | None = None,
        limit: int = 100,
    ) -> tuple[TodoImportAuditRecord, ...]:
        actor = _required_text(actor_id, "actor_id", MAX_ACTOR_ID_LENGTH)
        if not isinstance(space_id, int) or isinstance(space_id, bool) or space_id <= 0:
            raise ValidationError("space_id must be a positive integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
            raise ValidationError("limit must be between 1 and 500")
        self._space_access.require_space_member(space_id=space_id, user_id=actor)
        return self._repository.list_import_audits(
            space_id=space_id,
            source_item_id=_optional_text(
                source_item_id,
                "source_item_id",
                MAX_TODO_SOURCE_ITEM_ID_LENGTH,
            ),
            trigger_type=_trigger_type(trigger_type),
            imported_by=_optional_text(imported_by, "imported_by", MAX_ACTOR_ID_LENGTH),
            limit=limit,
        )


def _required_text(value: object, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} is required")
    normalized = value.strip()
    if len(normalized) > maximum:
        raise ValidationError(f"{field} exceeds the maximum length")
    return normalized


def _optional_text(value: object, field: str, maximum: int) -> str | None:
    if value is None:
        return None
    return _required_text(value, field, maximum)


def _trigger_type(value: object) -> TodoImportTriggerType | None:
    if value is None:
        return None
    if value not in ("manual", "auto"):
        raise ValidationError("trigger_type must be manual or auto")
    return value  # type: ignore[return-value]


__all__ = ["TodoImportAuditQueryService"]
