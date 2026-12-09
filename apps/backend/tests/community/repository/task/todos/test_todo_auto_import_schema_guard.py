"""The additive schema guard heals a pre-scheduling-era auto-import table."""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text

from agentclaw.community.core.repository.implementations.task.todos.schema_guard import (
    ADDITIVE_COLUMNS,
    ensure_todo_auto_import_rule_schema,
)
from agentclaw.community.core.repository.implementations.task.todos.todo_auto_import_repository import (
    TodoAutoImportRepository,
)
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportRuleStatus,
    TodoAutoImportScheduleType,
)

# The 2026-11-25 table: every base column, none of the additive automation
# columns that later migrations introduced.  This is the shape production had
# when the tick/API started failing with MySQL 1054 on ``.name``.
_LEGACY_TABLE_DDL = """
CREATE TABLE ac_todo_source_import_rule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id VARCHAR(64) NOT NULL,
    space_id BIGINT NOT NULL,
    source_type VARCHAR(32) NOT NULL DEFAULT 'dima',
    source_container_ids_json TEXT NOT NULL,
    filter_text TEXT NOT NULL,
    bot_id VARCHAR(256) NOT NULL,
    status VARCHAR(32) NOT NULL,
    cursor_updated_at DATETIME NULL,
    created_by VARCHAR(256) NOT NULL,
    env VARCHAR(20) NOT NULL,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


def _replace_with_legacy_table(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS ac_todo_source_import_rule"))
        conn.execute(text(_LEGACY_TABLE_DDL))
        conn.execute(
            text(
                "INSERT INTO ac_todo_source_import_rule ("
                "rule_id, space_id, source_type, source_container_ids_json, "
                "filter_text, bot_id, status, created_by, env, avernet_tenant"
                ") VALUES ("
                "'legacy_rule', 7, 'dima', '[\"W1\"]', 'legacy filter', "
                "'bot_1', 'enabled', 'user_1', 'dev', 'teamclaw'"
                ")"
            )
        )


def test_guard_adds_missing_columns_and_preserves_legacy_rows(engine, db) -> None:
    _replace_with_legacy_table(engine)
    before = {column["name"] for column in inspect(engine).get_columns("ac_todo_source_import_rule")}
    assert "name" not in before
    assert "schedule_type" not in before

    repo = TodoAutoImportRepository(db)
    rules = repo.list_rules()

    after = {column["name"] for column in inspect(engine).get_columns("ac_todo_source_import_rule")}
    assert {column.name for column in ADDITIVE_COLUMNS} <= after
    assert [rule.rule_id for rule in rules] == ["legacy_rule"]
    legacy = rules[0]
    assert legacy.name == "未命名自动化"
    assert legacy.schedule_type is TodoAutoImportScheduleType.INTERVAL
    assert legacy.trigger_interval_seconds == 1800
    assert legacy.timeout_secs == 1800
    assert legacy.status is TodoAutoImportRuleStatus.ENABLED


def test_guard_is_idempotent_and_keeps_writes_working(engine, db) -> None:
    _replace_with_legacy_table(engine)
    ensure_todo_auto_import_rule_schema(db)
    ensure_todo_auto_import_rule_schema(db)

    repo = TodoAutoImportRepository(db)
    created = repo.create_rule(
        space_id=7,
        name="每日导入",
        source_container_ids=("W1",),
        filter_text="只导入高优任务",
        bot_id="bot_1",
        scheduler_bot_id="scheduler_bot",
        trigger_interval_seconds=1800,
        schedule_type=TodoAutoImportScheduleType.CRON,
        cron_expression="0 9 * * 1-5",
        timeout_secs=900,
        created_by="user_1",
    )

    assert created.name == "每日导入"
    assert created.schedule_type is TodoAutoImportScheduleType.CRON
    assert created.timeout_secs == 900
    assert repo.get_rule(rule_id=created.rule_id) == created


def test_guard_is_a_noop_without_the_table(engine, db) -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS ac_todo_source_import_rule"))

    # Must not raise and must not invent the table.
    ensure_todo_auto_import_rule_schema(db)
    assert not inspect(engine).has_table("ac_todo_source_import_rule")


def test_guard_can_be_disabled_for_odc_only_environments(engine, db, monkeypatch) -> None:
    _replace_with_legacy_table(engine)
    monkeypatch.setenv("TODO_AUTO_IMPORT_SCHEMA_GUARD", "disabled")

    ensure_todo_auto_import_rule_schema(db)

    columns = {column["name"] for column in inspect(engine).get_columns("ac_todo_source_import_rule")}
    assert "name" not in columns
