"""Regression for mysql-connector's single-statement DELIMITER preprocessor."""

from __future__ import annotations

import pytest

from secbaas.community.spi.database._mysqlconnector_compat import (
    disable_mysql_connector_script_splitting,
)


def _insert_sql(content: str) -> bytes:
    escaped = content.replace("'", "''")
    return (
        "INSERT INTO baas_bot_run_queue_chunk (run_id, seq, chunk_type, content, "
        f"metadata) VALUES ('run-1', 1, 'agent', '{escaped}', NULL)"
    ).encode()


def _split(sql: bytes) -> bytes:
    mysql_scripting = pytest.importorskip("mysql.connector._scripting")
    return next(mysql_scripting.split_multi_statement(sql))["mappable_stmt"]


def test_disabled_splitter_preserves_previously_crashing_text() -> None:
    disable_mysql_connector_script_splitting()
    raw = "run migration: delimiter —x\nsee DELIMITER to split\nrows"
    stmt = _insert_sql(raw)
    assert _split(stmt) == stmt


def test_disabled_splitter_preserves_previously_mangled_text() -> None:
    disable_mysql_connector_script_splitting()
    raw = "use DELIMITER to split\nrows"
    stmt = _insert_sql(raw)
    assert _split(stmt) == stmt


def test_disabled_splitter_is_idempotent() -> None:
    disable_mysql_connector_script_splitting()
    disable_mysql_connector_script_splitting()
    raw = "a delimiter\tb"
    stmt = _insert_sql(raw)
    assert _split(stmt) == stmt
