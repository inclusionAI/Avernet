"""Actual SQLite baseline → additive upgrade; MySQL DDL shape is not live validation."""

from pathlib import Path
import re

from sqlalchemy import Column, MetaData, Table, create_engine, inspect, text
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateColumn, CreateTable

from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabTaskModel,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    BUSINESS_TABLES,
    ProductProfileRow,
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collaboration_models import (
    DSL_TABLES,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence import (
    collaboration_models,
)

ADDITIONS = {
    ProductProfileRow.__table__: {"execution_engine"},
    ColletRow.__table__: {"execution_engine", "execution_snapshot"},
    ColletRolloutRow.__table__: {"root_rollout_id", "generation"},
    StageRolloutRow.__table__: {"node_key", "active_task_id"},
    ContextCollabTaskModel.__table__: {
        "execution_engine",
        "collet_id",
        "collet_rollout_id",
        "stage_rollout_id",
        "predecessor_task_id",
    },
}


def test_additive_sqlite_upgrade_preserves_real_legacy_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'upgrade.db'}")
    baseline = MetaData()
    for table in [*BUSINESS_TABLES, ContextCollabTaskModel.__table__]:
        Table(
            table.name,
            baseline,
            *(
                Column(
                    c.name,
                    c.type,
                    primary_key=c.primary_key,
                    nullable=c.nullable,
                    server_default=c.server_default,
                )
                for c in table.columns
                if c.name not in ADDITIONS.get(table, set())
            ),
        )
    baseline.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO ac_context_collab_task (id,task_id,collab_context_id,task_version,task_data,env,avernet_tenant) VALUES (1,'old-task','old-collet',1,'{}','test','default')"
            )
        )
        for table, names in ADDITIONS.items():
            for name in names:
                column = table.c[name]
                assert column.nullable
                connection.exec_driver_sql(
                    f"ALTER TABLE {table.name} ADD COLUMN "
                    + str(CreateColumn(column).compile(dialect=engine.dialect))
                )
    for table in DSL_TABLES:
        table.create(engine)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT task_id,task_data,execution_engine FROM ac_context_collab_task"
            )
        ).one()
        assert tuple(row) == ("old-task", "{}", None)
    for table, names in ADDITIONS.items():
        columns = {c["name"]: c for c in inspect(engine).get_columns(table.name)}
        assert all(columns[name]["nullable"] for name in names)
    engine.dispose()


def test_mysql_migration_is_additive_commented_and_matches_new_table_columns():
    path = (
        Path(collaboration_models.__file__).parents[2]
        / "sql"
        / "2026_12_08_collaboration_dsl.sql"
    )
    ddl = path.read_text()
    assert not re.search(
        r"CREATE TABLE (?:IF NOT EXISTS )?ac_context_collab_task\s*\(", ddl, re.I
    )
    assert not re.search(
        r"\b(?:DROP|FOREIGN KEY|REFERENCES)\b",
        "\n".join(line for line in ddl.splitlines() if not line.startswith("--")),
        re.I,
    )
    for table, names in ADDITIONS.items():
        for name in names:
            assert re.search(r"ADD COLUMN " + name + r"\b[^\n]+ COMMENT ", ddl)
    for table in DSL_TABLES:
        section = re.split(
            r"\)\s*ENGINE=",
            ddl.split("CREATE TABLE " + table.name + " (", 1)[1],
            maxsplit=1,
        )[0]
        for column in table.columns:
            assert column.name in section
        assert "COMMENT" in str(CreateTable(table).compile(dialect=mysql.dialect()))


def test_dispatch_table_uses_task_dispatch_name():
    engine = create_engine("sqlite://")
    try:
        collaboration_models.CollaborationDispatchRow.__table__.create(engine)
        assert inspect(engine).get_table_names() == ["ac_context_collab_task_dispatch"]
    finally:
        engine.dispose()


def test_dispatch_collet_identity_matches_unsigned_parent():
    from agentclaw.community.core.task.context_collab.l6_products.persistence.collaboration_models import (
        CollaborationDispatchRow,
    )

    assert "UNSIGNED" in str(
        CollaborationDispatchRow.collet_id.type.compile(dialect=mysql.dialect())
    )
    assert (
        CollaborationDispatchRow.__table__.dialect_options["mysql"]["charset"]
        == "utf8mb4"
    )
