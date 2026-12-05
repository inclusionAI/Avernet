from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.services.todo_import_audit_service import (
    TodoImportAuditQueryService,
)
from agentclaw.community.core.task.todos.todo_import_models import (
    TodoImportAuditRecord,
)

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


class _Access:
    def __init__(self, *, member: bool = True) -> None:
        self.member = member
        self.calls: list[dict[str, Any]] = []

    def require_space_member(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if not self.member:
            raise ValidationError("not a space member")


class _Repository:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def list_import_audits(self, **kwargs: Any) -> tuple[TodoImportAuditRecord, ...]:
        self.calls.append(kwargs)
        return (
            TodoImportAuditRecord(
                audit_id="audit_1",
                todo_id="todo_1",
                space_id=7,
                source_type="dima",
                source_container_id="P1",
                source_item_id="DIM-1",
                trigger_type="auto",
                imported_by="system:auto_import",
                trigger_rule_id="rule_1",
                action="updated",
                detail="updated",
                created_at=NOW,
            ),
        )


def test_audit_query_requires_space_membership() -> None:
    repository = _Repository()
    access = _Access(member=False)
    service = TodoImportAuditQueryService(repository, access)

    with pytest.raises(ValidationError, match="not a space member"):
        service.list_audits(actor_id="outsider", space_id=7)

    assert repository.calls == []


def test_audit_query_normalizes_filters_and_returns_records() -> None:
    repository = _Repository()
    access = _Access()
    service = TodoImportAuditQueryService(repository, access)

    result = service.list_audits(
        actor_id=" user_1 ",
        space_id=7,
        source_item_id=" DIM-1 ",
        trigger_type="auto",
        imported_by=" system:auto_import ",
        limit=20,
    )

    assert result[0].audit_id == "audit_1"
    assert access.calls == [{"space_id": 7, "user_id": "user_1"}]
    assert repository.calls == [
        {
            "space_id": 7,
            "source_item_id": "DIM-1",
            "trigger_type": "auto",
            "imported_by": "system:auto_import",
            "limit": 20,
        }
    ]
