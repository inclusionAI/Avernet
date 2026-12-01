from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agentclaw.community.core.repository.implementations.task.todos.progress_projection_repository import (
    TodoProgressProjectionRepository,
)
from agentclaw.community.core.task.todos.errors import TodoStateConflictError
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _append(repo: TodoProgressProjectionRepository, step_id: str) -> None:
    repo.append_step(
        progress_step_id=step_id,
        todo_id="todo_1",
        stage_rollout_id=101,
        stage_code="stage_1",
        status=TodoProgressStageStatus.IN_PROGRESS,
        title="完成增量 A",
        detail="完成增量 A\n当前正在进行：开始 B",
        occurred_at="2026-11-27T12:00:00+00:00",
        model_version="todo-progress-test",
        last_message_id="m1",
        last_message_digest="a" * 64,
        previous_summary="完成增量 A",
        previous_ongoing="开始 B",
        last_seen_at=NOW,
    )


def test_append_step_also_upserts_the_stage_cursor(db) -> None:
    repo = TodoProgressProjectionRepository(db)

    _append(repo, "tps_1")
    _append(
        repo,
        "tps_2",
    )

    assert repo.get_cursor(todo_id="todo_1", stage_rollout_id=101) is not None
    assert [step.title for step in repo.list_steps(
        todo_id="todo_1", stage_rollout_id=101
    )] == ["完成增量 A", "完成增量 A"]

    cursor = repo.touch_cursor(
        todo_id="todo_1",
        stage_rollout_id=101,
        stage_code="stage_1",
        last_message_id="m2",
        last_message_digest="b" * 64,
        previous_summary="完成增量 B",
        previous_ongoing="等待人工验收",
        last_seen_at=NOW,
    )
    assert cursor.last_message_id == "m2"
    assert cursor.previous_ongoing == "等待人工验收"


def test_append_step_is_idempotency_guarded(db) -> None:
    repo = TodoProgressProjectionRepository(db)
    _append(repo, "tps_1")

    with pytest.raises(TodoStateConflictError, match="Todo progress step already exists"):
        _append(repo, "tps_1")
