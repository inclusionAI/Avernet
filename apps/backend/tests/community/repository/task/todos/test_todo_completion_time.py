from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
    TodoRepository,
)
from agentclaw.community.core.task.todos.completion_models import (
    TodoCompletion,
    TodoStatusTransition,
)
from agentclaw.community.core.task.todos.models import TodoStatus

EVENT_TIME = datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc)
SYNC_TIME = datetime(2026, 12, 4, 9, 40, tzinfo=timezone.utc)


def _started(db) -> tuple[TodoRepository, str]:
    repo = TodoRepository(db)
    todo = repo.create_todo(
        space_id=7,
        title="同步完成时间",
        description="低码完成后写入平台完成时间",
        bot_id="bot_1",
        bot_name="Bot One",
        created_by="user_1",
    )
    repo.transition_status(
        todo_id=todo.todo_id,
        expected_status=TodoStatus.NOT_STARTED,
        new_status=TodoStatus.IN_PROGRESS,
    )
    return repo, todo.todo_id


def _completion(
    *,
    event_id: str = "product-runtime:1001:ACCEPTANCE_SUCCEED",
    completed_at: datetime = EVENT_TIME,
    source: str = "product_event",
) -> TodoCompletion:
    return TodoCompletion(
        completed_at=completed_at,
        completion_synced_at=SYNC_TIME,
        completion_source=source,  # type: ignore[arg-type]
        completion_event_id=event_id,
        occurred_at=completed_at,
        trigger_source="product_state_sync",
    )


def test_complete_todo_persists_business_time_and_append_only_history(db) -> None:
    repo, todo_id = _started(db)

    record = repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=_completion(),
    )

    assert record.status is TodoStatus.COMPLETED
    assert record.completed_at == EVENT_TIME
    assert record.completion_synced_at == SYNC_TIME
    assert record.completion_source == "product_event"
    assert record.completion_event_id == "product-runtime:1001:ACCEPTANCE_SUCCEED"

    history = repo.list_status_history(todo_id=todo_id)
    completion_rows = [row for row in history if row.to_status is TodoStatus.COMPLETED]
    assert len(completion_rows) == 1
    assert completion_rows[0].occurred_at == EVENT_TIME
    assert completion_rows[0].synced_at == SYNC_TIME
    assert completion_rows[0].trigger_source == "product_state_sync"
    assert completion_rows[0].completion_source == "product_event"


def test_duplicate_completion_does_not_overwrite_time_or_duplicate_history(db) -> None:
    repo, todo_id = _started(db)
    completion = _completion()
    repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=completion,
    )

    replay = repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=completion,
    )
    later = repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=_completion(
            event_id="product-runtime:9999:ACCEPTANCE_SUCCEED",
            completed_at=EVENT_TIME - timedelta(minutes=10),
        ),
    )

    assert replay.completed_at == EVENT_TIME
    assert later.completed_at == EVENT_TIME
    history = repo.list_status_history(todo_id=todo_id)
    assert [row for row in history if row.to_status is TodoStatus.COMPLETED] == [
        history[-1]
    ]


def test_reopen_clears_current_completion_but_keeps_history(db) -> None:
    repo, todo_id = _started(db)
    repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=_completion(),
    )

    reopened = repo.transition_status(
        todo_id=todo_id,
        expected_status=TodoStatus.COMPLETED,
        new_status=TodoStatus.IN_PROGRESS,
        transition=TodoStatusTransition(
            trigger_source="reopen",
            synced_at=SYNC_TIME + timedelta(minutes=5),
            reason="reopened for another round",
        ),
    )

    assert reopened.status is TodoStatus.IN_PROGRESS
    assert reopened.completed_at is None
    assert reopened.completion_synced_at is None
    assert reopened.completion_source is None
    assert reopened.completion_event_id is None
    history = repo.list_status_history(todo_id=todo_id)
    assert any(
        row.to_status is TodoStatus.COMPLETED and row.completed_at == EVENT_TIME
        for row in history
    )
    assert history[-1].to_status is TodoStatus.IN_PROGRESS
    assert history[-1].trigger_source == "reopen"


def test_completion_and_history_roll_back_together(db, monkeypatch) -> None:
    repo, todo_id = _started(db)

    def _explode(*args, **kwargs):
        raise RuntimeError("history write failed")

    monkeypatch.setattr(repo, "_append_status_history", _explode)

    with pytest.raises(RuntimeError):
        repo.complete_todo(
            todo_id=todo_id,
            expected_status=TodoStatus.IN_PROGRESS,
            completion=_completion(),
        )

    current = repo.get_todo(todo_id=todo_id)
    assert current.status is TodoStatus.IN_PROGRESS
    assert current.completed_at is None
    assert not any(
        row.to_status is TodoStatus.COMPLETED
        for row in repo.list_status_history(todo_id=todo_id)
    )


def test_reopen_then_complete_again_keeps_both_rounds_in_history(db) -> None:
    repo, todo_id = _started(db)
    repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=_completion(),
    )
    repo.transition_status(
        todo_id=todo_id,
        expected_status=TodoStatus.COMPLETED,
        new_status=TodoStatus.IN_PROGRESS,
        transition=TodoStatusTransition(
            trigger_source="reopen",
            synced_at=SYNC_TIME + timedelta(minutes=5),
        ),
    )

    second_event = EVENT_TIME + timedelta(days=1)
    completed_again = repo.complete_todo(
        todo_id=todo_id,
        expected_status=TodoStatus.IN_PROGRESS,
        completion=TodoCompletion(
            completed_at=second_event,
            completion_synced_at=SYNC_TIME + timedelta(minutes=10),
            completion_source="product_event",
            completion_event_id="product-runtime:1001:ACCEPTANCE_SUCCEED",
            occurred_at=second_event,
            trigger_source="product_state_sync",
        ),
    )

    assert completed_again.completed_at == second_event
    completion_rows = [
        row
        for row in repo.list_status_history(todo_id=todo_id)
        if row.to_status is TodoStatus.COMPLETED
    ]
    assert [row.completed_at for row in completion_rows] == [EVENT_TIME, second_event]
