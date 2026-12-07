from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime

import pytest

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoAcceptanceModel,
    TodoImportAuditModel,
    TodoModel,
    TodoSourceBindingModel,
)
from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
    TodoRepository,
)
from agentclaw.community.core.task.todos.errors import (
    TodoNotFoundError,
    TodoSourceAlreadyImportedError,
    TodoStateConflictError,
)
from agentclaw.community.core.task.todos.models import AcceptanceVerdict, TodoStatus
from agentclaw.community.core.task.todos.source_models import TodoSourceInput
from agentclaw.community.core.task.todos.todo_import_models import (
    TodoImportAction,
    TodoImportAuditInput,
    TodoImportTriggerContext,
)
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope


def _create(repo: TodoRepository, **overrides):
    values = {
        "space_id": 7,
        "title": "Build workbench",
        "description": "Implement automatic Todo execution",
        "bot_id": "bot_1",
        "bot_name": "Bot One",
        "created_by": "user_1",
    }
    values.update(overrides)
    return repo.create_todo(**values)


def _transition(
    repo: TodoRepository,
    todo_id: str,
    expected: TodoStatus,
    target: TodoStatus,
):
    return repo.transition_status(
        todo_id=todo_id,
        expected_status=expected,
        new_status=target,
    )


def _set_gmt_modified(db, todo_id: str, value: datetime) -> None:
    with db.orm_session() as session:
        session.query(TodoModel).filter(TodoModel.todo_id == todo_id).update(
            {"gmt_modified": value}
        )


def _source(**overrides) -> TodoSourceInput:
    values = {
        "source_type": "dima",
        "container_id": "P1",
        "item_id": "2026112000000000001",
        "url": "https://dima.example/items/2026112000000000001",
        "updated_at": "2026-11-20T12:00:00Z",
        "metadata": {
            "processor_id": "149844",
            "processor_name": "张三",
        },
    }
    values.update(overrides)
    return TodoSourceInput(**values)


def test_create_and_get_todo_defaults_to_pending(db):
    repo = TodoRepository(db)

    created = _create(repo)
    loaded = repo.get_todo(todo_id=created.todo_id)

    assert created.todo_id.startswith("todo_")
    assert loaded == created
    assert loaded.status is TodoStatus.PENDING
    assert loaded.collab_context_id is None

    with db.orm_session() as session:
        assert session.query(TodoSourceBindingModel).count() == 0


def test_create_todo_persists_dima_source_binding(db):
    repo = TodoRepository(db)

    created = _create(repo, source=_source())

    with db.orm_session() as session:
        binding = session.query(TodoSourceBindingModel).one()
        assert binding.todo_id == created.todo_id
        assert binding.space_id == 7
        assert binding.source_type == "dima"
        assert binding.source_container_id == "P1"
        assert binding.source_item_id == "2026112000000000001"
        assert binding.source_url == "https://dima.example/items/2026112000000000001"
        assert binding.source_updated_at == "2026-11-20T12:00:00Z"
        assert binding.source_metadata_json == (
            '{"processor_id":"149844","processor_name":"张三"}'
        )
        assert json.loads(binding.source_metadata_json) == {
            "processor_id": "149844",
            "processor_name": "张三",
        }
        assert binding.imported_by == "user_1"


def test_import_audit_is_written_in_the_creation_transaction(db):
    repo = TodoRepository(db)
    audit = TodoImportAuditInput(
        trigger=TodoImportTriggerContext(
            trigger_type="manual",
            imported_by="user_1",
        ),
        action=TodoImportAction.CREATED,
        detail="created",
    )

    created = _create(repo, source=_source(), import_audit=audit)

    with db.orm_session() as session:
        row = session.query(TodoImportAuditModel).one()
        assert row.todo_id == created.todo_id
        assert row.source_item_id == "2026112000000000001"
        assert row.trigger_type == "manual"
        assert row.imported_by == "user_1"
        assert row.action == "created"


def test_import_audit_failure_rolls_back_todo_and_binding(db, monkeypatch):
    repo = TodoRepository(db)
    audit = TodoImportAuditInput(
        trigger=TodoImportTriggerContext(
            trigger_type="manual",
            imported_by="user_1",
        ),
        action=TodoImportAction.CREATED,
    )

    def fail_audit(**kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(repo, "_import_audit_model", fail_audit)

    with pytest.raises(RuntimeError, match="audit store unavailable"):
        _create(repo, source=_source(), import_audit=audit)

    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 0
        assert session.query(TodoSourceBindingModel).count() == 0
        assert session.query(TodoImportAuditModel).count() == 0


def test_update_imported_todo_refreshes_mapping_and_appends_audit(db):
    repo = TodoRepository(db)
    existing = _create(repo, source=_source())
    refreshed_source = _source(
        container_id="P2",
        url="https://dima.example/items/updated",
        updated_at="2026-11-21T12:00:00Z",
        metadata={"processor_id": "owner_2", "processor_name": "李四"},
    )

    outcome = repo.update_imported_todo(
        space_id=7,
        todo_id=existing.todo_id,
        title="Updated title",
        description="Updated description",
        owner_user_id="owner_2",
        owner_user_name="李四",
        source=refreshed_source,
        import_audit=TodoImportAuditInput(
            trigger=TodoImportTriggerContext(
                trigger_type="auto",
                imported_by="system:auto_import",
                trigger_rule_id="rule_1",
            ),
            action=TodoImportAction.UPDATED,
        ),
    )

    assert outcome.action is TodoImportAction.UPDATED
    assert outcome.todo.title == "Updated title"
    assert outcome.todo.description == "Updated description"
    assert outcome.todo.owner_id == "owner_2"
    assert outcome.todo.owner_name == "李四"
    with db.orm_session() as session:
        binding = session.query(TodoSourceBindingModel).one()
        assert binding.source_container_id == "P2"
        assert binding.source_url == "https://dima.example/items/updated"
        assert binding.source_updated_at == "2026-11-21T12:00:00Z"
        audit = session.query(TodoImportAuditModel).one()
        assert audit.action == "updated"
        assert audit.trigger_type == "auto"
        assert audit.trigger_rule_id == "rule_1"


def test_repeated_import_is_unchanged_and_still_audited(db):
    repo = TodoRepository(db)
    existing = _create(repo, source=_source())
    audit = TodoImportAuditInput(
        trigger=TodoImportTriggerContext(
            trigger_type="auto",
            imported_by="system:auto_import",
        ),
        action=TodoImportAction.UPDATED,
    )
    first = repo.update_imported_todo(
        space_id=7,
        todo_id=existing.todo_id,
        title=existing.title,
        description=existing.description,
        owner_user_id="149844",
        owner_user_name="张三",
        source=_source(),
        import_audit=audit,
    )
    second = repo.update_imported_todo(
        space_id=7,
        todo_id=existing.todo_id,
        title=existing.title,
        description=existing.description,
        owner_user_id="149844",
        owner_user_name="张三",
        source=_source(),
        import_audit=audit,
    )

    assert first.action is TodoImportAction.UPDATED
    assert second.action is TodoImportAction.UNCHANGED
    with db.orm_session() as session:
        assert session.query(TodoImportAuditModel).count() == 2


def test_list_import_audits_filters_by_source_trigger_and_operator(db):
    repo = TodoRepository(db)
    repo.record_import_failure(
        space_id=7,
        source=_source(item_id="manual_item"),
        import_audit=TodoImportAuditInput(
            trigger=TodoImportTriggerContext(
                trigger_type="manual",
                imported_by="user_1",
            ),
            action=TodoImportAction.FAILED,
            detail="db unavailable",
        ),
    )
    repo.record_import_failure(
        space_id=7,
        source=_source(item_id="auto_item"),
        import_audit=TodoImportAuditInput(
            trigger=TodoImportTriggerContext(
                trigger_type="auto",
                imported_by="system:auto_import",
            ),
            action=TodoImportAction.FAILED,
            detail="source unavailable",
        ),
    )

    assert [
        row.source_item_id
        for row in repo.list_import_audits(space_id=7, source_item_id="manual_item")
    ] == ["manual_item"]
    assert [
        row.source_item_id
        for row in repo.list_import_audits(space_id=7, trigger_type="auto")
    ] == ["auto_item"]
    assert [
        row.source_item_id
        for row in repo.list_import_audits(space_id=7, imported_by="user_1")
    ] == ["manual_item"]


def test_duplicate_dima_source_in_same_space_returns_existing_todo(db):
    repo = TodoRepository(db)
    existing = _create(repo, source=_source())

    with pytest.raises(TodoSourceAlreadyImportedError) as error:
        _create(repo, title="duplicate", source=_source(container_id="P2"))

    assert error.value.existing_todo_id == existing.todo_id


def test_same_dima_source_in_another_space_is_allowed(db):
    repo = TodoRepository(db)

    first = _create(repo, source=_source())
    second = _create(repo, space_id=8, source=_source(container_id="P2"))

    assert first.todo_id != second.todo_id
    with db.orm_session() as session:
        assert session.query(TodoSourceBindingModel).count() == 2


def test_source_binding_duplicate_race_rolls_back_new_todo(db, monkeypatch):
    repo = TodoRepository(db)
    existing = _create(repo, source=_source())
    original_find = repo._find_source_todo_id
    calls = 0

    def miss_precheck_then_find(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return original_find(**kwargs)

    monkeypatch.setattr(repo, "_find_source_todo_id", miss_precheck_then_find)

    with pytest.raises(TodoSourceAlreadyImportedError) as error:
        _create(repo, title="racing duplicate", source=_source())

    assert error.value.existing_todo_id == existing.todo_id
    with db.orm_session() as session:
        assert session.query(TodoModel).count() == 1
        assert session.query(TodoSourceBindingModel).count() == 1


def test_list_todos_filters_status_search_bot_and_paginates_in_database(db):
    repo = TodoRepository(db)
    first = _create(repo, title="Alpha", bot_name="Research Bot")
    second = _create(
        repo,
        title="Beta",
        description="alpha in description",
        bot_id="bot_2",
        bot_name="Writer",
    )
    _transition(repo, second.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    gamma = _create(repo, title="Gamma", description="alpha", bot_id="bot_3")
    _create(repo, space_id=8, title="Alpha elsewhere")
    _set_gmt_modified(db, first.todo_id, datetime(2026, 11, 30, 9, 0, 0))
    _set_gmt_modified(db, second.todo_id, datetime(2026, 11, 30, 10, 0, 0))
    _set_gmt_modified(db, gamma.todo_id, datetime(2026, 11, 30, 8, 0, 0))

    page = repo.list_todos(
        space_id=7,
        keyword="alpha",
        status=TodoStatus.PENDING,
        bot_id=None,
        page=1,
        page_size=1,
    )

    assert page.total == 2
    assert page.items == (repo.get_todo(todo_id=first.todo_id),)


def test_list_todos_orders_by_updated_time_desc_then_id_desc_before_paging(db):
    repo = TodoRepository(db)
    oldest = _create(repo, title="oldest")
    newest = _create(repo, title="newest")
    tie_older_id = _create(repo, title="tie older id")
    tie_newer_id = _create(repo, title="tie newer id")
    _set_gmt_modified(db, oldest.todo_id, datetime(2026, 11, 30, 10, 0, 0))
    _set_gmt_modified(db, newest.todo_id, datetime(2026, 11, 30, 12, 0, 0))
    _set_gmt_modified(db, tie_older_id.todo_id, datetime(2026, 11, 30, 11, 0, 0))
    _set_gmt_modified(db, tie_newer_id.todo_id, datetime(2026, 11, 30, 11, 0, 0))

    first_page = repo.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        page=1,
        page_size=3,
    )
    second_page = repo.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        page=2,
        page_size=3,
    )

    assert first_page.total == 4
    assert [todo.todo_id for todo in first_page.items] == [
        newest.todo_id,
        tie_newer_id.todo_id,
        tie_older_id.todo_id,
    ]
    assert [todo.todo_id for todo in second_page.items] == [oldest.todo_id]


def test_list_todos_status_filter_also_uses_updated_time_desc(db):
    repo = TodoRepository(db)
    older_pending = _create(repo, title="older pending")
    running = _create(repo, title="running ignored")
    newer_pending = _create(repo, title="newer pending")
    _transition(repo, running.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    _set_gmt_modified(db, older_pending.todo_id, datetime(2026, 11, 30, 9, 0, 0))
    _set_gmt_modified(db, running.todo_id, datetime(2026, 11, 30, 13, 0, 0))
    _set_gmt_modified(db, newer_pending.todo_id, datetime(2026, 11, 30, 10, 0, 0))

    page = repo.list_todos(
        space_id=7,
        keyword=None,
        status=TodoStatus.PENDING,
        bot_id=None,
        page=1,
        page_size=10,
    )

    assert page.total == 2
    assert [todo.todo_id for todo in page.items] == [
        newer_pending.todo_id,
        older_pending.todo_id,
    ]


def test_list_todos_bot_filter_keeps_updated_time_desc_order(db):
    repo = TodoRepository(db)
    older_bot = _create(repo, title="older bot", bot_id="bot_1")
    other_bot = _create(repo, title="other bot", bot_id="bot_2")
    newer_bot = _create(repo, title="newer bot", bot_id="bot_1")
    _set_gmt_modified(db, older_bot.todo_id, datetime(2026, 11, 30, 9, 0, 0))
    _set_gmt_modified(db, other_bot.todo_id, datetime(2026, 11, 30, 13, 0, 0))
    _set_gmt_modified(db, newer_bot.todo_id, datetime(2026, 11, 30, 10, 0, 0))

    page = repo.list_todos(
        space_id=7,
        keyword="bot",
        status=None,
        bot_id="bot_1",
        page=1,
        page_size=10,
    )

    assert page.total == 2
    assert [todo.todo_id for todo in page.items] == [
        newer_bot.todo_id,
        older_bot.todo_id,
    ]


def test_business_transition_advances_updated_at_and_moves_todo_to_top(db):
    repo = TodoRepository(db)
    changing = _create(repo, title="changing")
    other = _create(repo, title="other")
    _set_gmt_modified(db, changing.todo_id, datetime(2026, 11, 30, 9, 0, 0))
    _set_gmt_modified(db, other.todo_id, datetime(2026, 11, 30, 10, 0, 0))

    _transition(repo, changing.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    page = repo.list_todos(
        space_id=7,
        keyword=None,
        status=None,
        bot_id=None,
        page=1,
        page_size=10,
    )

    assert page.items[0].todo_id == changing.todo_id
    assert page.items[0].updated_at > datetime(2026, 11, 30, 10, 0, 0)


def test_list_todos_by_status_is_oldest_first_and_limited(db):
    repo = TodoRepository(db)
    first = _create(repo, title="first")
    second = _create(repo, title="second")
    _create(repo, title="third")
    _transition(repo, second.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)

    pending = repo.list_todos_by_status(status=TodoStatus.PENDING, limit=1)
    running = repo.list_todos_by_status(status=TodoStatus.IN_PROGRESS, limit=10)

    assert [todo.todo_id for todo in pending] == [first.todo_id]
    assert [todo.todo_id for todo in running] == [second.todo_id]


def test_bind_context_if_pending_attaches_once_without_changing_status(db):
    repo = TodoRepository(db)
    created = _create(repo)

    bound = repo.bind_context_if_pending(
        todo_id=created.todo_id,
        collab_context_id="context_1",
    )

    assert bound.status is TodoStatus.PENDING
    assert bound.collab_context_id == "context_1"
    with pytest.raises(TodoStateConflictError, match="already has"):
        repo.bind_context_if_pending(
            todo_id=created.todo_id,
            collab_context_id="context_2",
        )


def test_bind_context_requires_pending_and_non_empty_id(db):
    repo = TodoRepository(db)
    created = _create(repo)

    with pytest.raises(TodoStateConflictError, match="required"):
        repo.bind_context_if_pending(todo_id=created.todo_id, collab_context_id="")

    _transition(repo, created.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    with pytest.raises(TodoStateConflictError, match="pending"):
        repo.bind_context_if_pending(
            todo_id=created.todo_id,
            collab_context_id="context_1",
        )


def test_transition_status_requires_expected_status(db):
    repo = TodoRepository(db)
    created = _create(repo)

    running = _transition(
        repo,
        created.todo_id,
        TodoStatus.PENDING,
        TodoStatus.IN_PROGRESS,
    )

    assert running.status is TodoStatus.IN_PROGRESS
    with pytest.raises(TodoStateConflictError, match="expected pending"):
        _transition(
            repo,
            created.todo_id,
            TodoStatus.PENDING,
            TodoStatus.IN_PROGRESS,
        )


def test_list_product_todos_excludes_processed_rows_before_limiting(db):
    repo = TodoRepository(db)
    first = _create(repo, title="First")
    second = _create(repo, title="Second")
    repo.bind_product_collet(todo_id=first.todo_id, product_collet_id=101)
    repo.bind_product_collet(todo_id=second.todo_id, product_collet_id=102)
    _transition(repo, first.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    _transition(repo, second.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)

    rows = repo.list_product_todos_by_statuses(
        statuses=(TodoStatus.IN_PROGRESS,),
        limit=1,
        excluded_todo_ids=(first.todo_id,),
    )

    assert tuple(row.todo_id for row in rows) == (second.todo_id,)


def test_repository_isolates_tenants_for_reads_and_scheduler_scans(db):
    repo = TodoRepository(db)
    with avernet_tenant_scope("tenant-a"):
        created = _create(repo)

    with avernet_tenant_scope("tenant-b"):
        with pytest.raises(TodoNotFoundError):
            repo.get_todo(todo_id=created.todo_id)
        assert repo.list_todos_by_status(status=TodoStatus.PENDING, limit=10) == ()
        assert (
            repo.list_todos(
                space_id=7,
                keyword=None,
                status=None,
                bot_id=None,
                page=1,
                page_size=20,
            ).total
            == 0
        )


def test_repository_isolates_environments(db, monkeypatch):
    repo = TodoRepository(db)
    monkeypatch.setenv("SERVER_ENV", "pre")
    created = _create(repo)

    monkeypatch.setenv("SERVER_ENV", "prod")
    with pytest.raises(TodoNotFoundError):
        repo.get_todo(todo_id=created.todo_id)
    assert repo.list_todos_by_status(status=TodoStatus.PENDING, limit=10) == ()


def test_source_identity_is_scoped_by_tenant(db):
    repo = TodoRepository(db)

    with avernet_tenant_scope("tenant-a"):
        first = _create(repo, source=_source())
    with avernet_tenant_scope("tenant-b"):
        second = _create(repo, source=_source())

    assert first.todo_id != second.todo_id


def test_source_identity_is_scoped_by_environment(db, monkeypatch):
    repo = TodoRepository(db)

    monkeypatch.setenv("SERVER_ENV", "pre")
    first = _create(repo, source=_source())
    monkeypatch.setenv("SERVER_ENV", "prod")
    second = _create(repo, source=_source())

    assert first.todo_id != second.todo_id


@pytest.mark.parametrize(
    "verdict,target_status",
    [
        (AcceptanceVerdict.APPROVED, TodoStatus.COMPLETED),
        (AcceptanceVerdict.REJECTED, TodoStatus.IN_PROGRESS),
    ],
)
def test_record_acceptance_requires_pending_acceptance_and_persists_decision(
    db, verdict, target_status
):
    repo = TodoRepository(db)
    created = _create(repo)
    _transition(repo, created.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    _transition(
        repo,
        created.todo_id,
        TodoStatus.IN_PROGRESS,
        TodoStatus.PENDING_ACCEPTANCE,
    )

    updated = repo.record_acceptance(
        todo_id=created.todo_id,
        acceptance_id="decision_1",
        verdict=verdict,
        message="reviewed",
        author_id="user_1",
    )

    assert updated.status is target_status
    with db.orm_session() as session:
        decisions = session.query(TodoAcceptanceModel).all()
        assert len(decisions) == 1
        assert decisions[0].acceptance_id == "decision_1"
        assert decisions[0].todo_id == created.todo_id
        assert decisions[0].verdict == verdict.value


def test_record_acceptance_replays_same_decision_idempotently(db):
    repo = TodoRepository(db)
    created = _create(repo)
    _transition(repo, created.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    _transition(
        repo,
        created.todo_id,
        TodoStatus.IN_PROGRESS,
        TodoStatus.PENDING_ACCEPTANCE,
    )

    first = repo.record_acceptance(
        todo_id=created.todo_id,
        acceptance_id="decision_1",
        verdict=AcceptanceVerdict.REJECTED,
        message="revise section 2",
        author_id="user_1",
    )
    second = repo.record_acceptance(
        todo_id=created.todo_id,
        acceptance_id="decision_1",
        verdict=AcceptanceVerdict.REJECTED,
        message="revise section 2",
        author_id="user_1",
    )

    assert first.status is TodoStatus.IN_PROGRESS
    assert second.status is TodoStatus.IN_PROGRESS
    with db.orm_session() as session:
        assert session.query(TodoAcceptanceModel).count() == 1


def test_record_acceptance_rejects_conflicting_replay(db):
    repo = TodoRepository(db)
    created = _create(repo)
    _transition(repo, created.todo_id, TodoStatus.PENDING, TodoStatus.IN_PROGRESS)
    _transition(
        repo,
        created.todo_id,
        TodoStatus.IN_PROGRESS,
        TodoStatus.PENDING_ACCEPTANCE,
    )
    repo.record_acceptance(
        todo_id=created.todo_id,
        acceptance_id="decision_1",
        verdict=AcceptanceVerdict.APPROVED,
        message="approved",
        author_id="user_1",
    )

    with pytest.raises(TodoStateConflictError, match="different decision"):
        repo.record_acceptance(
            todo_id=created.todo_id,
            acceptance_id="decision_1",
            verdict=AcceptanceVerdict.APPROVED,
            message="changed",
            author_id="user_1",
        )



def test_record_acceptance_rejects_other_states_without_writing_history(db):
    repo = TodoRepository(db)
    created = _create(repo)

    with pytest.raises(TodoStateConflictError, match="pending acceptance"):
        repo.record_acceptance(
            todo_id=created.todo_id,
            acceptance_id="decision_1",
            verdict=AcceptanceVerdict.APPROVED,
            message="ok",
            author_id="user_1",
        )

    with db.orm_session() as session:
        assert session.query(TodoAcceptanceModel).count() == 0


def test_unknown_todo_raises_not_found_for_addressed_operations(db):
    repo = TodoRepository(db)

    with pytest.raises(TodoNotFoundError):
        repo.get_todo(todo_id="todo_missing")
    with pytest.raises(TodoNotFoundError):
        repo.bind_context_if_pending(
            todo_id="todo_missing",
            collab_context_id="context",
        )
    with pytest.raises(TodoNotFoundError):
        repo.transition_status(
            todo_id="todo_missing",
            expected_status=TodoStatus.PENDING,
            new_status=TodoStatus.IN_PROGRESS,
        )
    with pytest.raises(TodoNotFoundError):
        repo.record_acceptance(
            todo_id="todo_missing",
            acceptance_id="decision_missing",
            verdict=AcceptanceVerdict.APPROVED,
            message="",
            author_id="user_1",
        )


def test_database_write_failure_is_not_swallowed(db):
    repo = TodoRepository(db)

    class BrokenSession:
        def add(self, _record):
            raise RuntimeError("write failed")

    @contextmanager
    def broken_transaction():
        yield BrokenSession()

    repo._transaction = broken_transaction  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="write failed"):
        _create(repo)


def test_todo_execution_replaces_previous_active_credential(db):
    import hashlib

    from agentclaw.community.core.repository.implementations.task.todos.todo_artifact_repository import (
        TodoArtifactRepository,
    )
    from agentclaw.community.core.task.todos.artifact_models import TodoExecutionStatus

    todo_repo = TodoRepository(db)
    artifact_repo = TodoArtifactRepository(db)
    todo = _create(todo_repo)
    todo_repo.bind_context_if_pending(todo_id=todo.todo_id, collab_context_id="ctx_1")

    first = artifact_repo.create_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
        token_hash=hashlib.sha256(b"first").hexdigest(),
        executor_id="bot_1",
    )
    second = artifact_repo.create_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
        token_hash=hashlib.sha256(b"second").hexdigest(),
        executor_id="bot_1",
    )

    assert artifact_repo.get_execution(execution_id=first.execution_id).status is TodoExecutionStatus.REPLACED
    assert artifact_repo.get_execution(execution_id=second.execution_id).status is TodoExecutionStatus.ACTIVE
    assert artifact_repo.get_execution(execution_id=second.execution_id).token_hash != "second"


def test_todo_execution_requires_current_bound_context(db):
    from agentclaw.community.core.repository.implementations.task.todos.todo_artifact_repository import (
        TodoArtifactRepository,
    )

    todo_repo = TodoRepository(db)
    artifact_repo = TodoArtifactRepository(db)
    todo = _create(todo_repo)
    todo_repo.bind_context_if_pending(todo_id=todo.todo_id, collab_context_id="ctx_1")

    with pytest.raises(TodoStateConflictError, match="Context"):
        artifact_repo.create_execution(
            todo_id=todo.todo_id,
            collab_context_id="ctx_untrusted",
            token_hash="a" * 64,
            executor_id="bot_1",
        )


def test_todo_execution_completion_is_scoped_and_idempotent(db):
    from agentclaw.community.core.repository.implementations.task.todos.todo_artifact_repository import (
        TodoArtifactRepository,
    )
    from agentclaw.community.core.task.todos.artifact_models import TodoExecutionStatus

    todo_repo = TodoRepository(db)
    artifact_repo = TodoArtifactRepository(db)
    todo = _create(todo_repo)
    todo_repo.bind_context_if_pending(todo_id=todo.todo_id, collab_context_id="ctx_1")
    execution = artifact_repo.create_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
        token_hash="a" * 64,
        executor_id="bot_1",
    )

    artifact_repo.complete_active_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_other",
    )
    assert (
        artifact_repo.get_execution(execution_id=execution.execution_id).status
        is TodoExecutionStatus.ACTIVE
    )

    artifact_repo.complete_active_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
    )
    artifact_repo.complete_active_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
    )
    assert (
        artifact_repo.get_execution(execution_id=execution.execution_id).status
        is TodoExecutionStatus.COMPLETED
    )


def test_todo_artifact_repository_is_idempotent_and_scopes_artifact_to_todo(db):
    from agentclaw.community.core.repository.implementations.task.todos.todo_artifact_repository import (
        TodoArtifactRepository,
    )
    from agentclaw.community.core.task.todos.artifact_models import TodoArtifactKind
    from agentclaw.community.core.task.todos.errors import TodoArtifactNotFoundError

    todo_repo = TodoRepository(db)
    artifact_repo = TodoArtifactRepository(db)
    todo = _create(todo_repo)
    other = _create(todo_repo)
    todo_repo.bind_context_if_pending(todo_id=todo.todo_id, collab_context_id="ctx_1")
    execution = artifact_repo.create_execution(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
        token_hash="a" * 64,
        executor_id="bot_1",
    )
    values = dict(
        todo_id=todo.todo_id,
        collab_context_id="ctx_1",
        execution_id=execution.execution_id,
        artifact_name="summary",
        artifact_kind=TodoArtifactKind.TEXT,
        content={"kind": "text", "text": "done"},
        content_hash="b" * 64,
        creator="bot_1",
    )

    first = artifact_repo.create_artifact(**values)
    second = artifact_repo.create_artifact(**values)

    assert first.artifact_id == second.artifact_id
    assert artifact_repo.list_artifacts(todo_id=todo.todo_id) == (first,)
    with pytest.raises(TodoArtifactNotFoundError):
        artifact_repo.get_artifact(todo_id=other.todo_id, artifact_id=first.artifact_id)


def test_create_todo_persists_owner_binding_and_projects_owner(db):
    from agentclaw.community.core.task.todos.stage_models import TodoParticipantBinding

    repo = TodoRepository(db)
    created = _create(
        repo,
        participant_bindings=(
            TodoParticipantBinding(
                key="todo_owner",
                label="待办负责人",
                subject_type="human",
                subject_id="owner_1",
                subject_name="Owner One",
            ),
        ),
    )

    assert created.owner_id == "owner_1"
    assert created.owner_name == "Owner One"
    with db.orm_session() as session:
        row = session.query(TodoModel).filter_by(todo_id=created.todo_id).one()
        assert json.loads(row.participant_bindings_json) == [
            {
                "key": "todo_owner",
                "label": "待办负责人",
                "subject_type": "human",
                "subject_id": "owner_1",
                "subject_name": "Owner One",
            }
        ]


def test_legacy_todo_without_owner_binding_falls_back_to_creator_without_backfill(db):
    repo = TodoRepository(db)
    created = _create(repo, created_by="creator_1")

    loaded = repo.get_todo(todo_id=created.todo_id)

    assert loaded.owner_id == "creator_1"
    assert loaded.owner_name == "creator_1"
    with db.orm_session() as session:
        row = session.query(TodoModel).filter_by(todo_id=created.todo_id).one()
        assert row.participant_bindings_json == "[]"
