"""Idempotent additive-schema reconciliation for Todo auto-import rules.

``ac_todo_source_import_rule`` was created before the automation scheduling
columns of ``2026_11_27_todo_auto_import_*`` and
``2026_12_02_todo_auto_import_schedule_upgrade.sql``.  Production applies DDL
out of band, so a deployment can run code that maps those columns while the
table it talks to still lacks them.  Because the ORM selects every mapped
column and both the auto-import tick and the ``auto-import-rules`` API issue
full-row SELECTs, one missing column turns every read into MySQL 1054
(``Unknown column ... in 'field list'``).

This guard closes that window on the first repository use: it inspects the live
table and adds only the additive, defaulted columns that are absent.  It is
deliberately narrow (one table, known additive columns, no destructive DDL) and
idempotent, so it is safe to run on every fresh process even when the operator
already applied the migrations.  When the runtime account cannot ALTER the
table the guard logs the exact migration to apply and leaves the request path
unchanged instead of hiding the failure.
"""

from __future__ import annotations

import logging
import os
import threading
import weakref
from dataclasses import dataclass

from sqlalchemy import inspect, text

logger = logging.getLogger(__name__)

TABLE_NAME = "ac_todo_source_import_rule"


@dataclass(frozen=True)
class _AdditiveColumn:
    """One additive column with a definition accepted by MySQL and SQLite."""

    name: str
    definition: str
    comment: str = ""


# Columns added after the original 2026-11-25 table, in model order.  Every one
# is nullable or carries a constant default, so adding it cannot fail on rows
# that already exist.  ``name`` and the scheduling trio are the columns whose
# absence broke the online tick/API; the dispatch/audit columns are included so
# a table that is stale by more than one release also heals in the same pass.
ADDITIVE_COLUMNS: tuple[_AdditiveColumn, ...] = (
    _AdditiveColumn("name", "varchar(128) NOT NULL DEFAULT '未命名自动化'", "自动化名称"),
    _AdditiveColumn(
        "scheduler_bot_id",
        "varchar(256) NULL",
        "创建者名下用于执行定时自动化的 Bot 标识；历史规则可为空",
    ),
    _AdditiveColumn(
        "trigger_interval_seconds",
        "int NOT NULL DEFAULT 1800",
        "自动化触发间隔秒数",
    ),
    _AdditiveColumn(
        "schedule_type",
        "varchar(16) NOT NULL DEFAULT 'interval'",
        "调度类型：interval 固定间隔；cron 自定义周期",
    ),
    _AdditiveColumn(
        "cron_expression",
        "varchar(128) NOT NULL DEFAULT '*/30 * * * *'",
        "外部 Agent 使用的五段 Cron 调度表达式",
    ),
    _AdditiveColumn(
        "timeout_secs",
        "int NOT NULL DEFAULT 1800",
        "单次自动化执行超时秒数",
    ),
    _AdditiveColumn(
        "last_triggered_at",
        "datetime NULL",
        "最近一次定时派发时间",
    ),
    _AdditiveColumn(
        "last_trigger_status",
        "varchar(32) NULL",
        "最近一次定时派发结果：dispatching/dispatched/failed",
    ),
)

_SUPPORTED_DIALECTS = frozenset({"mysql", "mariadb", "sqlite"})
_GUARDED_DATABASES: "weakref.WeakSet[object]" = weakref.WeakSet()
_GUARD_LOCK = threading.Lock()

# Production DDL normally runs through ODC.  The in-process guard is only an
# additive safety net; an environment that requires strict ODC-only changes can
# disable it without touching code.  Unset/empty keeps the safety net on.
_DISABLED_VALUES = frozenset({"0", "false", "off", "disabled", "no"})


def _guard_disabled() -> bool:
    return os.getenv("TODO_AUTO_IMPORT_SCHEMA_GUARD", "").strip().lower() in _DISABLED_VALUES


def _add_column_sql(column: _AdditiveColumn, dialect: str) -> str:
    """Render one ``ALTER TABLE ... ADD COLUMN`` for the target dialect."""

    definition = f"`{column.name}` {column.definition}"
    if dialect == "mysql" and column.comment:
        quoted = column.comment.replace("'", "''")
        definition += f" COMMENT '{quoted}'"
    return f"ALTER TABLE `{TABLE_NAME}` ADD COLUMN {definition}"


def _reconcile(db) -> None:
    with db.orm_session() as session:
        connection = session.connection()
        dialect = connection.dialect.name
        if dialect not in _SUPPORTED_DIALECTS:
            logger.debug(
                "todo auto-import schema guard skipped on dialect %s", dialect
            )
            return
        inspector = inspect(connection)
        if not inspector.has_table(TABLE_NAME):
            # A fresh deployment creates the full table through create_all or
            # the install DDL; there is nothing to backfill yet.
            return
        present = {column["name"] for column in inspector.get_columns(TABLE_NAME)}
        missing = [column for column in ADDITIVE_COLUMNS if column.name not in present]
        if not missing:
            return
        for column in missing:
            session.execute(text(_add_column_sql(column, dialect)))
        session.commit()
        logger.warning(
            "todo auto-import schema guard added missing columns %s to %s",
            [column.name for column in missing],
            TABLE_NAME,
        )


def ensure_todo_auto_import_rule_schema(db) -> None:
    """Ensure the additive auto-import columns exist, once per database handle.

    Never raises: a schema guard must not turn a degraded feature into a boot or
    request failure.  Failures are logged with the migration that owns the DDL
    so the operator can repair an account without ALTER privilege.
    """

    if _guard_disabled():
        return
    if db in _GUARDED_DATABASES:
        return
    with _GUARD_LOCK:
        if db in _GUARDED_DATABASES:
            return
        try:
            _reconcile(db)
        except Exception:  # pragma: no cover - depends on live DB privileges
            logger.warning(
                "todo auto-import schema guard could not reconcile %s; apply "
                "2026_12_09_todo_auto_import_rule_schema_guard.sql manually",
                TABLE_NAME,
                exc_info=True,
            )
        finally:
            # Mark regardless of outcome: retrying destructive-adjacent DDL on
            # every request would add load without changing the answer.
            _GUARDED_DATABASES.add(db)
