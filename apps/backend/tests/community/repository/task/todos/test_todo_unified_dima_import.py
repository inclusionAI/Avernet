from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoImportAuditModel,
    TodoModel,
    TodoSourceBindingModel,
)
from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
    TodoRepository,
)
from agentclaw.community.core.spaces.models import SpaceRecord, SpaceType
from agentclaw.community.core.task.todos.errors import (
    TodoSourceAlreadyImportedError,
)
from agentclaw.community.core.task.todos.import_models import (
    TodoImportTriggerContext,
    TodoImportTriggerType,
)
from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoDimaImportItem,
    TodoDimaImportStatus,
    TodoExecutorKind,
    TodoExecutorSelection,
    TodoOwnerInput,
)
from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
    TodoProductCreationService,
)
from agentclaw.community.core.task.todos.services.todo_service import TodoService
from agentclaw.community.core.task.todos.source_models import TodoSourceInput

NOW = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)


def _space() -> SpaceRecord:
    return SpaceRecord(
        id=7,
        space_code="space-7",
        space_type=SpaceType.TEAM,
        name="Team Space",
        personal_owner_id=None,
        env="test",
        created_by="user_1",
        updated_by="user_1",
        gmt_created=NOW,
        gmt_modified=NOW,
    )


class _SpaceAccess:
    def require_space_member(
        self, *, space_id: int, user_id: str, env: str | None = None
    ):
        return _space(), SimpleNamespace(user_id=user_id)


class _Bots:
    def list_live_by_bot_id(self, bot_id: str):
        return [
            {
                "bot_id": bot_id,
                "owner_id": "user_1",
                "space_id": 7,
                "bot_name": "Import Bot",
            }
        ]


class _Unused:
    pass


def _source(**overrides: Any) -> TodoSourceInput:
    values: dict[str, Any] = {
        "source_type": "dima",
        "container_id": "P100",
        "item_id": "2026120700000000001",
        "url": "https://dima.example/items/2026120700000000001",
        "updated_at": "2026-12-07T07:00:00Z",
        "source_owner_id": "149844",
        "source_owner_name": "张三",
        "source_status": "处理中",
        "priority": "P1",
        "created_at": "2026-12-01T01:00:00Z",
        "completed_at": None,
        "metadata": {"processor_id": "149844", "processor_name": "张三"},
    }
    values.update(overrides)
    return TodoSourceInput(**values)


def _item(**overrides: Any) -> TodoDimaImportItem:
    values: dict[str, Any] = {
        "title": "统一 Dima 导入",
        "description": "manual and auto share one service",
        "source": _source(),
    }
    values.update(overrides)
    return TodoDimaImportItem(**values)


def _service(db):
    repository = TodoRepository(db)
    todos = TodoService(
        repository=repository,
        space_access=_SpaceAccess(),
        bot_repository=_Bots(),
        collaboration=_Unused(),
        execution=_Unused(),
    )
    return (
        TodoProductCreationService(
            todos=todos,
            bot_teams=_Unused(),
            template_creation=_Unused(),
            product_profiles=_Unused(),
            repository=repository,
        ),
        repository,
    )


def _import(service, trigger_type: TodoImportTriggerType, actor: str, item):
    return service.import_dima_todo(
        space_id=7,
        actor_id=actor,
        executor=TodoExecutorSelection(type=TodoExecutorKind.BOT, id="bot_1"),
        owner=TodoOwnerInput(user_id=f"fallback_{actor}", user_name=actor),
        item=item,
        trigger=TodoImportTriggerContext(
            trigger_type=trigger_type,
            imported_by=actor,
            rule_id="rule_1" if trigger_type is TodoImportTriggerType.AUTO else None,
        ),
    )


def test_manual_then_auto_import_keeps_one_todo_and_same_business_fields(db):
    service, repository = _service(db)

    manual = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert manual.status is TodoDimaImportStatus.IMPORTED
    assert manual.todo is not None

    refreshed_item = _item(
        title="统一 Dima 导入（已更新）",
        description="refreshed by auto",
        source=_source(
            updated_at="2026-12-07T07:30:00Z",
            source_status="已完成",
            priority="P0",
            completed_at="2026-12-07T07:29:00Z",
        ),
    )
    auto = _import(service, TodoImportTriggerType.AUTO, "rule_owner", refreshed_item)
    assert auto.status is TodoDimaImportStatus.UPDATED
    assert auto.todo_id == manual.todo_id
    assert auto.todo is not None
    assert auto.todo.title == refreshed_item.title
    assert auto.todo.description == refreshed_item.description
    assert auto.todo.source_status == "已完成"
    assert auto.todo.priority == "P0"
    # Dima processor owns the Todo; trigger actors never do.
    assert auto.todo.owner_id == "149844"
    assert auto.todo.owner_name == "张三"
    assert auto.todo.imported_by == "rule_owner"
    assert auto.todo.import_trigger_type == "auto"

    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 1
        assert session.query(TodoSourceBindingModel).count() == 1
        binding = session.query(TodoSourceBindingModel).one()
        assert binding.source_status == "已完成"
        assert binding.source_priority == "P0"
        assert binding.source_completed_at == "2026-12-07T07:29:00Z"
        assert binding.trigger_type == "auto"
        assert binding.imported_by == "rule_owner"
        assert session.query(TodoImportAuditModel).count() == 2

    audits = repository.list_import_audits(
        space_id=7, source_item_id="2026120700000000001"
    )
    assert [record.trigger_type for record in audits] == [
        TodoImportTriggerType.AUTO,
        TodoImportTriggerType.MANUAL,
    ]
    assert [record.imported_by for record in audits] == ["rule_owner", "manual_user"]
    assert all(record.todo_owner_id == "149844" for record in audits)
    assert [record.outcome.value for record in audits] == ["updated", "created"]


def test_auto_then_manual_and_repeat_are_idempotent(db):
    service, repository = _service(db)

    first = _import(service, TodoImportTriggerType.AUTO, "rule_owner", _item())
    assert first.status is TodoDimaImportStatus.IMPORTED

    second = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert second.status is TodoDimaImportStatus.DUPLICATE
    assert second.todo_id == first.todo_id

    third = _import(service, TodoImportTriggerType.AUTO, "rule_owner", _item())
    assert third.status is TodoDimaImportStatus.DUPLICATE
    assert third.todo_id == first.todo_id

    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 1
        assert session.query(TodoSourceBindingModel).count() == 1
        assert session.query(TodoImportAuditModel).count() == 3

    audits = repository.list_import_audits(todo_id=first.todo_id)
    assert [record.outcome.value for record in audits] == [
        "unchanged",
        "unchanged",
        "created",
    ]


def test_unique_identity_blocks_a_second_todo_and_returns_existing_id(db):
    repository = TodoRepository(db)
    first = repository.create_todo(
        space_id=7,
        title="first",
        description="",
        bot_id="bot_1",
        bot_name="Import Bot",
        created_by="manual_user",
        source=_source(),
    )

    with pytest.raises(TodoSourceAlreadyImportedError) as error:
        repository.create_todo(
            space_id=7,
            title="second",
            description="",
            bot_id="bot_1",
            bot_name="Import Bot",
            created_by="auto_user",
            source=_source(container_id="P200"),
        )
    assert error.value.existing_todo_id == first.todo_id

    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 1
        assert session.query(TodoSourceBindingModel).count() == 1


def test_audit_write_failure_rolls_back_todo_and_binding_then_retry_succeeds(
    db, monkeypatch
):
    service, repository = _service(db)
    original = TodoRepository._import_audit_model

    def _boom(**kwargs):
        raise RuntimeError("audit insert failed")

    monkeypatch.setattr(TodoRepository, "_import_audit_model", staticmethod(_boom))
    failed = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert failed.status is TodoDimaImportStatus.FAILED
    assert failed.todo_id is None

    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 0
        assert session.query(TodoSourceBindingModel).count() == 0

    monkeypatch.setattr(TodoRepository, "_import_audit_model", staticmethod(original))
    retried = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert retried.status is TodoDimaImportStatus.IMPORTED
    assert retried.todo is not None

    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 1
        assert session.query(TodoSourceBindingModel).count() == 1


def test_refresh_updates_owner_and_preserves_platform_status(db):
    service, repository = _service(db)
    created = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert created.todo is not None

    changed_owner = _item(
        source=_source(
            updated_at="2026-12-07T08:10:00Z",
            source_owner_id="200001",
            source_owner_name="李四",
            metadata={"processor_id": "200001", "processor_name": "李四"},
        )
    )
    updated = _import(service, TodoImportTriggerType.AUTO, "rule_owner", changed_owner)
    assert updated.status is TodoDimaImportStatus.UPDATED
    assert updated.todo is not None
    assert updated.todo.owner_id == "200001"
    assert updated.todo.owner_name == "李四"
    assert updated.todo.status is TodoStatus.NOT_STARTED

    with db.orm_session() as session:
        row = session.query(TodoModel).one()
        assert row.status == TodoStatus.NOT_STARTED.value


def test_partial_manual_resync_preserves_source_snapshot_and_owner(db):
    service, repository = _service(db)
    created = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert created.todo is not None

    partial = TodoDimaImportItem(
        title="统一 Dima 导入（局部刷新）",
        description="partial snapshot",
        source=TodoSourceInput(
            source_type="dima",
            container_id="P100",
            item_id="2026120700000000001",
        ),
    )
    updated = _import(service, TodoImportTriggerType.AUTO, "rule_owner", partial)
    assert updated.status is TodoDimaImportStatus.UPDATED
    assert updated.todo is not None
    # Omitted source facts must not be cleared by a partial re-import, and the
    # owner must not flip to the trigger fallback identity.
    assert updated.todo.source_owner_id == "149844"
    assert updated.todo.source_owner_name == "张三"
    assert updated.todo.source_status == "处理中"
    assert updated.todo.priority == "P1"
    assert updated.todo.owner_id == "149844"
    with db.orm_session() as session:
        binding = session.query(TodoSourceBindingModel).one()
        assert binding.source_owner_id == "149844"
        assert binding.source_status == "处理中"
        assert binding.source_priority == "P1"
        assert binding.source_completed_at is None


def test_trace_id_is_persisted_and_queryable(db):
    service, repository = _service(db)
    result = service.import_dima_todo(
        space_id=7,
        actor_id="manual_user",
        executor=TodoExecutorSelection(type=TodoExecutorKind.BOT, id="bot_1"),
        owner=TodoOwnerInput(user_id="fallback", user_name="fallback"),
        item=_item(),
        trigger=TodoImportTriggerContext(
            trigger_type=TodoImportTriggerType.MANUAL,
            imported_by="manual_user",
            trace_id="trace-410-001",
        ),
    )
    assert result.status is TodoDimaImportStatus.IMPORTED
    audits = repository.list_import_audits(space_id=7, trace_id="trace-410-001")
    assert len(audits) == 1
    assert audits[0].trace_id == "trace-410-001"
    assert audits[0].imported_by == "manual_user"


def test_import_audit_query_requires_an_authorized_scope(db):
    repository = TodoRepository(db)
    todos = TodoService(
        repository=repository,
        space_access=_SpaceAccess(),
        bot_repository=_Bots(),
        collaboration=_Unused(),
        execution=_Unused(),
    )
    with pytest.raises(ValidationError, match="space_id or todo_id"):
        todos.list_import_audits(actor_id="manual_user")


def test_metadata_processor_owner_change_is_applied_on_resync(db):
    service, repository = _service(db)
    first = _import(service, TodoImportTriggerType.MANUAL, "manual_user", _item())
    assert first.todo is not None
    assert first.todo.owner_id == "149844"

    metadata_only_owner_change = _item(
        source=_source(
            updated_at="2026-12-07T09:00:00Z",
            source_owner_id=None,
            source_owner_name=None,
            metadata={"processor_id": "200001", "processor_name": "李四"},
        )
    )
    updated = _import(
        service, TodoImportTriggerType.AUTO, "rule_owner", metadata_only_owner_change
    )
    assert updated.status is TodoDimaImportStatus.UPDATED
    assert updated.todo is not None
    assert updated.todo.owner_id == "200001"
    assert updated.todo.owner_name == "李四"
    with db.orm_session() as session:
        binding = session.query(TodoSourceBindingModel).one()
        assert binding.source_owner_id == "200001"
        assert binding.source_owner_name == "李四"
