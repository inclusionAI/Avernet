"""baas_bot_run_queue_chunk 索引与建表 SQL 守卫单测。

确保 ``baas_bot_run_queue_chunk`` 仅通过唯一约束 ``uk_run_seq (run_id, seq)``
覆盖 ``(run_id, seq)``，不再声明与之完全重复的普通二级索引 ``idx_run_seq``，
且 ``sqls/baas_schema.sql`` 与 ``sqls/migrate_baas_bot_run_queue_chunk.sql``
保持唯一键命名一致、无非法尾逗号且语法合法。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import UniqueConstraint, inspect

from secbaas.community.core.repository.bot_run_queue_chunk import (
    BotRunQueueChunkModel,
)
from secbaas.community.plugins.database.sqlite.sqlite_orm import SqliteOrmPlugin

BAAS_ROOT = Path(__file__).resolve().parents[5]
SQL_DIR = BAAS_ROOT / "sqls"
SCHEMA_SQL_PATHS = (
    SQL_DIR / "baas_schema.sql",
    SQL_DIR / "migrate_baas_bot_run_queue_chunk.sql",
)

_CREATE_CHUNK_HEADER_RE = re.compile(
    r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`?baas_bot_run_queue_chunk`?\s*\(",
    re.IGNORECASE,
)
_UNIQUE_KEY_RE = re.compile(
    r"^UNIQUE\s+(?:KEY|INDEX)(?:\s+`?(\w+)`?)?\s*\(([^)]+)\)(?:\s+.*)?$",
    re.IGNORECASE,
)
_SECONDARY_KEY_RE = re.compile(
    r"^(?:KEY|INDEX)(?:\s+`?(\w+)`?)?\s*\(([^)]+)\)(?:\s+.*)?$",
    re.IGNORECASE,
)


def _extract_create_chunk_table_body(sql_text: str) -> str:
    """用括号配对提取 baas_bot_run_queue_chunk 的 CREATE TABLE (...) 主体。"""
    match = _CREATE_CHUNK_HEADER_RE.search(sql_text)
    assert match is not None, "missing CREATE TABLE baas_bot_run_queue_chunk"

    start = match.end()
    depth = 1
    in_single_quote = False
    i = start
    while i < len(sql_text):
        ch = sql_text[i]
        if ch == "'" and (i == 0 or sql_text[i - 1] != "\\"):
            in_single_quote = not in_single_quote
        elif not in_single_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return sql_text[start:i]
        i += 1
    raise AssertionError("unterminated CREATE TABLE baas_bot_run_queue_chunk body")


def _split_top_level_clauses(body: str) -> list[str]:
    """按顶层逗号拆分 CREATE TABLE (...) 内部定义项（忽略括号和引号内逗号）。"""
    clauses: list[str] = []
    current: list[str] = []
    depth = 0
    in_single_quote = False
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "'" and (i == 0 or body[i - 1] != "\\"):
            in_single_quote = not in_single_quote
            current.append(ch)
        elif not in_single_quote:
            if ch == "(":
                depth += 1
                current.append(ch)
            elif ch == ")":
                depth -= 1
                assert depth >= 0, "unbalanced parentheses in CREATE TABLE body"
                current.append(ch)
            elif ch == "," and depth == 0:
                clauses.append("".join(current).strip())
                current = []
            else:
                current.append(ch)
        else:
            current.append(ch)
        i += 1
    assert not in_single_quote, "unterminated string literal in CREATE TABLE body"
    assert depth == 0, "unbalanced parentheses in CREATE TABLE body"
    clauses.append("".join(current).strip())
    return clauses


def _normalize_cols(raw_cols: str) -> tuple[str, ...]:
    return tuple(col.strip().strip("`").lower() for col in raw_cols.split(","))


def _mysql_chunk_body_to_sqlite_ddl(body: str) -> str:
    """将 baas_bot_run_queue_chunk 主体仅去除 MySQL 专有修饰后交由 SQLite 校验语法。"""
    # 保留原始逗号结构，仅去除 MySQL 专有修饰词，以便非法尾逗号仍会被 SQLite 拒绝
    normalized = re.sub(r"\s+COMMENT\s+'[^']*'", "", body, flags=re.IGNORECASE)
    normalized = re.sub(
        r"\bON\s+UPDATE\s+CURRENT_TIMESTAMP\b", "", normalized, flags=re.IGNORECASE
    )
    normalized = re.sub(r"\bAUTO_INCREMENT\b", "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\bunsigned\b", "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(
        r"\bUNIQUE\s+(?:KEY|INDEX)\s+`?(\w+)`?\s*\(([^)]+)\)",
        r"CONSTRAINT `\1` UNIQUE (\2)",
        normalized,
        flags=re.IGNORECASE,
    )
    return f"CREATE TABLE IF NOT EXISTS `baas_bot_run_queue_chunk` ({normalized});"


def test_orm_metadata_drops_redundant_idx_run_seq_and_keeps_uk_run_seq() -> None:
    table = BotRunQueueChunkModel.__table__
    assert table.name == "baas_bot_run_queue_chunk"

    unique_constraints = [
        constraint
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    uk_by_name = {
        constraint.name: tuple(col.name for col in constraint.columns)
        for constraint in unique_constraints
    }
    assert uk_by_name == {"uk_run_seq": ("run_id", "seq")}

    index_names = {idx.name for idx in table.indexes}
    assert "idx_run_seq" not in index_names

    duplicate_secondary_indexes = [
        idx.name
        for idx in table.indexes
        if tuple(col.name for col in idx.columns) == ("run_id", "seq")
    ]
    assert duplicate_secondary_indexes == []


def test_sqlalchemy_inspector_drops_redundant_idx_run_seq_and_keeps_uk_run_seq() -> (
    None
):
    plugin = SqliteOrmPlugin("sqlite:///:memory:")
    plugin.create_all()

    with plugin.orm_session() as session:
        inspector = inspect(session.get_bind())
        table_name = "baas_bot_run_queue_chunk"

        unique_constraints = inspector.get_unique_constraints(table_name)
        uk_by_name = {
            uc["name"]: tuple(uc["column_names"]) for uc in unique_constraints
        }
        assert uk_by_name == {"uk_run_seq": ("run_id", "seq")}

        indexes = inspector.get_indexes(table_name)
        assert all(idx["name"] != "idx_run_seq" for idx in indexes)
        duplicate_secondary_indexes = [
            idx["name"]
            for idx in indexes
            if tuple(idx["column_names"]) == ("run_id", "seq")
        ]
        assert duplicate_secondary_indexes == []


@pytest.mark.parametrize("sql_path", SCHEMA_SQL_PATHS, ids=lambda p: p.name)
def test_sql_schema_drops_redundant_idx_run_seq_and_normalizes_uk_run_seq(
    sql_path: Path,
) -> None:
    sql_text = sql_path.read_text(encoding="utf-8")

    # 全文件反例断言：不再出现冗余索引名 idx_run_seq 或旧唯一键别名 uq_run_seq
    assert "idx_run_seq" not in sql_text.lower()
    assert "uq_run_seq" not in sql_text.lower()

    body = _extract_create_chunk_table_body(sql_text)

    # 非法尾逗号守卫：右括号前不可残留逗号，拆分后不可出现空子句
    assert re.search(r",\s*$", body.strip()) is None
    clauses = _split_top_level_clauses(body)
    assert all(clause != "" for clause in clauses)

    unique_keys: list[tuple[str | None, tuple[str, ...]]] = []
    secondary_keys: list[tuple[str | None, tuple[str, ...]]] = []
    for clause in clauses:
        uk_match = _UNIQUE_KEY_RE.match(clause)
        if uk_match:
            unique_keys.append((uk_match.group(1), _normalize_cols(uk_match.group(2))))
            continue
        key_match = _SECONDARY_KEY_RE.match(clause)
        if key_match:
            secondary_keys.append(
                (key_match.group(1), _normalize_cols(key_match.group(2)))
            )

    assert unique_keys == [("uk_run_seq", ("run_id", "seq"))]
    assert all(name != "idx_run_seq" for name, _ in secondary_keys)
    assert all(cols != ("run_id", "seq") for _, cols in secondary_keys)

    # 方言归一化后交由 SQLite 真实建表，验证语法合法且 uk_run_seq 约束生效
    sqlite_ddl = _mysql_chunk_body_to_sqlite_ddl(body)
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(sqlite_ddl)
        conn.execute(
            "INSERT INTO baas_bot_run_queue_chunk (id, run_id, seq, chunk_type) "
            "VALUES (1, 'run-1', 1, 'delta')"
        )
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            conn.execute(
                "INSERT INTO baas_bot_run_queue_chunk (id, run_id, seq, chunk_type) "
                "VALUES (2, 'run-1', 1, 'final')"
            )
    finally:
        conn.close()
