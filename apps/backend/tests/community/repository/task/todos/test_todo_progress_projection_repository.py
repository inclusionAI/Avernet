from __future__ import annotations

from datetime import datetime, timezone


from agentclaw.community.core.repository.implementations.task.todos.progress_projection_repository import (
    TodoProgressProjectionRepository,
)
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgressStageStatus,
)

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _save(
    repo: TodoProgressProjectionRepository,
    step_id: str,
    *,
    title: str = "完成增量 A",
    stage_rollout_id: int = 101,
) -> None:
    repo.upsert_step(
        progress_step_id=step_id,
        todo_id="todo_1",
        stage_rollout_id=stage_rollout_id,
        stage_code="stage_1",
        status=TodoProgressStageStatus.IN_PROGRESS,
        title=title,
        detail="完成增量 A\n当前正在进行：开始 B",
        occurred_at="2026-11-27T12:00:00+00:00",
        model_version="todo-progress-test",
        last_message_id="m1",
        last_message_digest="a" * 64,
        previous_summary="完成增量 A",
        previous_ongoing="开始 B",
        last_seen_at=NOW,
    )


def test_upsert_step_also_upserts_the_stage_cursor(db) -> None:
    repo = TodoProgressProjectionRepository(db)

    _save(repo, "tps_1")
    _save(
        repo,
        "tps_2",
    )

    assert repo.get_cursor(todo_id="todo_1", stage_rollout_id=101) is not None
    assert [
        step.title for step in repo.list_steps(todo_id="todo_1", stage_rollout_id=101)
    ] == ["完成增量 A", "完成增量 A"]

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


def test_list_steps_for_stage_rollouts_batches_requested_stages(db) -> None:
    repo = TodoProgressProjectionRepository(db)
    _save(repo, "tps_101", stage_rollout_id=101)
    _save(repo, "tps_202", stage_rollout_id=202)

    steps = repo.list_steps_for_stage_rollouts(
        todo_id="todo_1",
        stage_rollout_ids=(101, 202),
    )

    assert [step.stage_rollout_id for step in steps] == [101, 202]
    assert repo.list_steps_for_stage_rollouts(
        todo_id="todo_1", stage_rollout_ids=()
    ) == ()


def test_upsert_step_updates_the_same_visible_phase(db) -> None:
    repo = TodoProgressProjectionRepository(db)
    _save(repo, "tps_1")
    _save(repo, "tps_1", title="已定位最终根因")

    steps = repo.list_steps(todo_id="todo_1", stage_rollout_id=101)

    assert len(steps) == 1
    assert steps[0].title == "已定位最终根因"


def test_upsert_step_completes_the_previous_visible_phase(db) -> None:
    repo = TodoProgressProjectionRepository(db)
    _save(repo, "tps_analysis")
    _save(repo, "tps_execution", title="已开始开发实现")

    steps = repo.list_steps(todo_id="todo_1", stage_rollout_id=101)

    assert [step.status for step in steps] == [
        TodoProgressStageStatus.COMPLETED,
        TodoProgressStageStatus.IN_PROGRESS,
    ]
