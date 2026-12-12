from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from agentclaw.community.core.repository.implementations.task.todos.todo_auto_import_repository import (
    TodoAutoImportRepository,
)
from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportCheckpoint,
    TodoAutoImportProgressStatus,
    TodoAutoImportRuleStatus,
    TodoAutoImportScheduleType,
    TodoAutoImportTriggerStatus,
)
from agentclaw.community.core.task.todos.errors import (
    TodoAutoImportCursorConflictError,
    TodoAutoImportRuleNotFoundError,
)

SOURCE_TIME = datetime(2026, 11, 25, 8, 0, tzinfo=timezone.utc)


def _create(repo: TodoAutoImportRepository, **overrides):
    values = {
        "space_id": 7,
        "name": "自动导入",
        "source_container_ids": ("W1", "P1"),
        "filter_text": "只导入需要我处理的高优任务",
        "bot_id": "bot_1",
        "scheduler_bot_id": "scheduler_bot",
        "trigger_interval_seconds": 1800,
        "schedule_type": TodoAutoImportScheduleType.INTERVAL,
        "timeout_secs": 1800,
        "cron_expression": "*/30 * * * *",
        "created_by": "user_1",
    }
    values.update(overrides)
    return repo.create_rule(**values)


def _checkpoint(**overrides) -> TodoAutoImportCheckpoint:
    values = {
        "source_container_id": "W1",
        "source_item_id": "2026112500000000001",
        "source_updated_at": SOURCE_TIME,
        "status": TodoAutoImportProgressStatus.IMPORTED,
        "todo_id": "todo_1",
        "detail": "created",
    }
    values.update(overrides)
    return TodoAutoImportCheckpoint(**values)


def test_management_listing_is_space_scoped_but_updates_are_owner_scoped(db) -> None:
    repo = TodoAutoImportRepository(db)
    created = _create(repo)
    same_space_peer = _create(repo, name="同空间同事规则", created_by="user_2")
    other = _create(repo, created_by="user_2", space_id=8)

    assert created.rule_id.startswith("todo_air_")
    assert created.status is TodoAutoImportRuleStatus.ENABLED
    assert created.cursor_updated_at is None
    assert repo.get_rule(rule_id=created.rule_id) == created
    assert repo.get_rule(rule_id=other.rule_id) == other
    assert repo.get_owned_rule(rule_id=created.rule_id, created_by="user_1") == created
    assert set(repo.list_rules(space_id=7)) == {created, same_space_peer}
    assert set(repo.list_rules()) == {created, same_space_peer, other}
    assert set(repo.list_rules(space_id=8)) == {other}
    assert set(repo.list_rules(status=TodoAutoImportRuleStatus.ENABLED)) == {
        created,
        same_space_peer,
        other,
    }
    assert set(repo.list_active_rules()) == {created, same_space_peer, other}
    assert set(repo.list_active_rules(space_id=7)) == {created, same_space_peer}

    updated = repo.update_rule(
        rule_id=created.rule_id,
        created_by="user_1",
        source_container_ids=("P2",),
        filter_text="只导入缺陷",
        bot_id="bot_2",
        scheduler_bot_id="scheduler_bot_2",
        trigger_interval_seconds=3600,
        schedule_type=TodoAutoImportScheduleType.CRON,
        cron_expression="0 9 * * 1-5",
        timeout_secs=3600,
        status=TodoAutoImportRuleStatus.DISABLED,
    )

    assert updated.source_container_ids == ("P2",)
    assert updated.filter_text == "只导入缺陷"
    assert updated.bot_id == "bot_2"
    assert updated.scheduler_bot_id == "scheduler_bot_2"
    assert updated.trigger_interval_seconds == 3600
    assert updated.schedule_type is TodoAutoImportScheduleType.CRON
    assert updated.cron_expression == "0 9 * * 1-5"
    assert updated.timeout_secs == 3600
    assert updated.status is TodoAutoImportRuleStatus.DISABLED
    assert repo.list_active_rules(space_id=7) == (same_space_peer,)
    with pytest.raises(TodoAutoImportRuleNotFoundError):
        repo.get_owned_rule(rule_id=created.rule_id, created_by="user_2")


def test_checkpoint_is_idempotent_per_source_version(db) -> None:
    repo = TodoAutoImportRepository(db)
    rule = _create(repo)

    first = repo.record_checkpoint(
        rule_id=rule.rule_id,
        checkpoint=_checkpoint(),
    )
    retried = repo.record_checkpoint(
        rule_id=rule.rule_id,
        checkpoint=replace(
            _checkpoint(),
            status=TodoAutoImportProgressStatus.DUPLICATE,
            detail="already imported",
        ),
    )

    assert retried.progress_id == first.progress_id
    assert retried.status is TodoAutoImportProgressStatus.DUPLICATE
    assert retried.detail == "already imported"
    assert len(repo.list_progress(rule_id=rule.rule_id)) == 1
    assert repo.get_rule(rule_id=rule.rule_id).cursor_updated_at is None


def test_due_rules_respect_interval_and_cron_schedules(db) -> None:
    repo = TodoAutoImportRepository(db)
    interval_rule = _create(repo)
    cron_rule = _create(
        repo,
        name="Cron 自动化",
        trigger_interval_seconds=3600,
        schedule_type=TodoAutoImportScheduleType.CRON,
        cron_expression="0 * * * *",
        timeout_secs=3600,
    )

    repo.mark_trigger_result(
        rule_id=interval_rule.rule_id,
        triggered_at=SOURCE_TIME,
        status=TodoAutoImportTriggerStatus.DISPATCHED,
    )
    repo.mark_trigger_result(
        rule_id=cron_rule.rule_id,
        triggered_at=SOURCE_TIME,
        status=TodoAutoImportTriggerStatus.DISPATCHED,
    )

    due_before_next_cron = repo.list_due_rules(
        now=SOURCE_TIME + timedelta(minutes=45),
        limit=2,
    )
    due_after_next_cron = repo.list_due_rules(
        now=SOURCE_TIME + timedelta(minutes=61),
        limit=2,
    )

    assert [rule.rule_id for rule in due_before_next_cron] == [interval_rule.rule_id]
    assert {rule.rule_id for rule in due_after_next_cron} == {
        interval_rule.rule_id,
        cron_rule.rule_id,
    }


def test_complete_scan_is_idempotent_and_only_moves_forward(db) -> None:
    repo = TodoAutoImportRepository(db)
    rule = _create(repo)

    completed = repo.complete_scan(
        rule_id=rule.rule_id,
        cursor_updated_at=SOURCE_TIME,
    )
    retried = repo.complete_scan(
        rule_id=rule.rule_id,
        cursor_updated_at=SOURCE_TIME,
    )

    assert completed.cursor_updated_at == SOURCE_TIME.replace(tzinfo=None)
    assert retried.cursor_updated_at == SOURCE_TIME.replace(tzinfo=None)

    with pytest.raises(TodoAutoImportCursorConflictError):
        repo.complete_scan(
            rule_id=rule.rule_id,
            cursor_updated_at=SOURCE_TIME - timedelta(seconds=1),
        )

    with pytest.raises(ValidationError, match="timezone-aware"):
        repo.complete_scan(
            rule_id=rule.rule_id,
            cursor_updated_at=SOURCE_TIME.replace(tzinfo=None),
        )


def test_progress_filters_by_container_item_and_source_version(db) -> None:
    repo = TodoAutoImportRepository(db)
    rule = _create(repo)
    repo.record_checkpoint(rule_id=rule.rule_id, checkpoint=_checkpoint())
    second_time = SOURCE_TIME + timedelta(minutes=1)
    second = repo.record_checkpoint(
        rule_id=rule.rule_id,
        checkpoint=_checkpoint(
            source_container_id="P1",
            source_item_id="2026112500000000002",
            source_updated_at=second_time,
            status=TodoAutoImportProgressStatus.SKIPPED,
            todo_id=None,
        ),
    )

    assert repo.list_progress(
        rule_id=rule.rule_id,
        source_container_id="P1",
    ) == (second,)
    assert repo.list_progress(
        rule_id=rule.rule_id,
        source_item_id=second.source_item_id,
        source_updated_at=second_time,
    ) == (second,)
