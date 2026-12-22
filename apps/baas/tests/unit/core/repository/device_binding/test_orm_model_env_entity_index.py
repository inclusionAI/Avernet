"""Regression tests for the (env, entity_id) index on ac_entity_device_binding.

The count+list pagination in OrmDeviceBindingRepository.list_bindings
filters on (env, entity_id) without an entity_type predicate. Whether the
planner can converge that query therefore depends purely on an index whose
prefix matches those two columns: with the old (env, entity_type, entity_id,
status) column order the entity_id term cannot tighten the range past the
env partition, and every execution degrades to scanning the whole env slice.

These tests pin, in order:

1. the model declares ``idx_env_entity_id``;
2. ``create_all`` materializes it on a fresh database;
3. the planner converges *both* predicates of the count and list SQL shapes
   through the new index;
4. a counterexample table carrying the old column order cannot converge
   entity_id for the same WHERE clause — the fix is the column order, not
   any other incidental change;
5. the query still isolates rows to the requested (env, entity_id) pair, so
   the index addition is behaviour-preserving.
"""

import sqlite3

from sqlalchemy import create_engine

from secbaas.community.core.repository.device_binding._orm_model import (
    DeviceBindingModel,
)
from secbaas.community.spi.database import Base

COUNT_SQL = (
    "SELECT count(id) FROM ac_entity_device_binding "
    "WHERE env = ? AND entity_id = ?"
)
LIST_SQL = (
    "SELECT id FROM ac_entity_device_binding "
    "WHERE env = ? AND entity_id = ? ORDER BY id DESC LIMIT ? OFFSET ?"
)


def _new_layout_connection():
    """Fresh database created from the model, i.e. what a new deployment gets."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[DeviceBindingModel.__table__])
    return engine, engine.raw_connection()


def _explain(conn, sql, params):
    """EXPLAIN QUERY PLAN details, robust to the driver's column layout."""
    cursor = conn.execute("EXPLAIN QUERY PLAN " + sql, params)
    columns = [column[0] for column in cursor.description]
    detail = columns.index("detail")
    return " | ".join(row[detail] for row in cursor.fetchall())


def test_model_declares_env_entity_id_index():
    indexes = {
        index.name: tuple(column.name for column in index.columns)
        for index in DeviceBindingModel.__table__.indexes
    }
    assert "idx_env_entity_id" in indexes, indexes
    assert indexes["idx_env_entity_id"] == ("env", "entity_id")


def test_create_all_materializes_env_entity_id_index():
    engine, conn = _new_layout_connection()
    try:
        rows = conn.execute(
            "PRAGMA index_list('ac_entity_device_binding')"
        ).fetchall()
        names = {row[1] for row in rows}
        assert "idx_env_entity_id" in names, names
    finally:
        conn.close()
        engine.dispose()


def test_count_and_list_plans_converge_both_predicates():
    engine, conn = _new_layout_connection()
    try:
        for sql, params in (
            (COUNT_SQL, ("prod", "entity-001")),
            (LIST_SQL, ("prod", "entity-001", 200, 0)),
        ):
            plan = _explain(conn, sql, params)
            assert "idx_env_entity_id" in plan, (sql, plan)
            assert "env=?" in plan, (sql, plan)
            assert "entity_id=?" in plan, (sql, plan)
    finally:
        conn.close()
        engine.dispose()


def test_old_column_order_cannot_converge_entity_id():
    """Counterexample: with the old (env, entity_type, entity_id, status)
    column order the same WHERE clause never converges entity_id, which is
    exactly the hot-path regression this index fixes."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE old_layout ("
            "id INTEGER PRIMARY KEY, "
            "env TEXT, "
            "entity_type TEXT, "
            "entity_id TEXT, "
            "status TEXT)"
        )
        conn.execute(
            "CREATE INDEX idx_env_entity_status "
            "ON old_layout (env, entity_type, entity_id, status)"
        )
        # Same predicate shape as list_bindings, transferred to the old table.
        count_sql = COUNT_SQL.replace("ac_entity_device_binding", "old_layout")
        list_sql = LIST_SQL.replace("ac_entity_device_binding", "old_layout")
        for sql, params in (
            (count_sql, ("prod", "entity-001")),
            (list_sql, ("prod", "entity-001", 200, 0)),
        ):
            plan = _explain(conn, sql, params)
            assert "entity_id=?" not in plan, (sql, plan)
    finally:
        conn.close()


def test_env_entity_query_isolates_rows():
    """Behaviour preservation: the paginated query returns only the rows of
    the requested (env, entity_id) pair, newest first."""
    engine, conn = _new_layout_connection()
    try:
        conn.execute(
            "INSERT INTO ac_entity_device_binding "
            "(id, env, entity_type, entity_id, device_id, device_provider, "
            " status, applied_by) VALUES "
            "(1, 'prod', 'bot',   'entity-001', 'dev-1', 'arca', 'ACTIVE',   't'), "
            "(2, 'pre',  'bot',   'entity-001', 'dev-2', 'arca', 'ACTIVE',   't'), "
            "(3, 'prod', 'staff', 'entity-001', 'dev-3', 'arca', 'PENDING',  't'), "
            "(4, 'prod', 'bot',   'entity-002', 'dev-4', 'arca', 'ACTIVE',   't'), "
            "(5, 'prod', 'bot',   'entity-002', 'dev-5', 'arca', 'RELEASED', 't')"
        )
        # entity-001@prod has exactly two bindings (ids 1 and 3): the pre row
        # and the other entity's rows must be excluded from count and list.
        count = conn.execute(COUNT_SQL, ("prod", "entity-001")).fetchone()[0]
        assert count == 2
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM ac_entity_device_binding "
                "WHERE env = ? AND entity_id = ? ORDER BY id DESC",
                ("prod", "entity-001"),
            ).fetchall()
        ]
        assert ids == [3, 1]
    finally:
        conn.close()
        engine.dispose()
