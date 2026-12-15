"""Contract tests pinning the three evolution control-plane DDL files to their ORM models
and OceanBase DDL review rules (研发规范 / 表结构检测).
"""

from pathlib import Path
import re

import pytest

from agentclaw.community.core.evolution_bindings.orm import EvolutionBindingModel
from agentclaw.community.core.evolution_catalog.orm import EvolutionReleaseModel
from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel

_SQL_DIR = Path(__file__).resolve().parents[3] / "sql"
_FORBIDDEN_TYPES = {"bit", "float", "double", "datetime", "enum", "set"}

_SPECS = [
    ("2026_12_03_evolution_binding.sql", EvolutionBindingModel),
    ("2026_12_03_evolution_plugin_release.sql", EvolutionReleaseModel),
    ("2026_12_04_evolution_run.sql", EvolutionRunModel),
]


def _parse_ddl(filename: str) -> tuple[str, dict[str, str], list[str], str]:
    body = "\n".join(
        line
        for line in (_SQL_DIR / filename).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("--")
    )
    match = re.search(r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+`(\w+)`\s*\(", body)
    assert match is not None, f"{filename}: CREATE TABLE with backticked name not found"
    table_name = match.group(1)

    columns: dict[str, str] = {}
    secondary_indexes: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(("UNIQUE KEY", "KEY ")):
            secondary_indexes.append(stripped)
            continue
        col_match = re.match(r"^\s*`(\w+)`\s+(.+?),?$", line)
        if col_match and not stripped.startswith(("PRIMARY", "UNIQUE", "KEY")):
            columns[col_match.group(1)] = col_match.group(2).strip()

    tail = body.rsplit(")", 1)[-1]
    return table_name, columns, secondary_indexes, tail


@pytest.mark.parametrize(
    ("filename", "model"),
    _SPECS,
    ids=[spec[0] for spec in _SPECS],
)
def test_evolution_ddl_matches_orm_and_oceanbase_rules(filename: str, model) -> None:
    table_name, columns, secondary_indexes, tail = _parse_ddl(filename)
    assert table_name == model.__tablename__

    orm_columns = [column.name for column in model.__table__.columns]
    assert sorted(columns) == sorted(orm_columns), (
        f"{filename}: DDL {sorted(columns)} vs ORM {sorted(orm_columns)}"
    )

    # 研发规范: every table must declare gmt_create / gmt_modified as timestamp with defaults.
    assert "gmt_create" in columns and "gmt_modified" in columns
    assert re.search(r"on\s+update\s+current_timestamp", columns["gmt_modified"], re.I)

    # 表结构检测: every column and the table itself must carry a non-empty COMMENT.
    assert re.search(r"COMMENT\s*=\s*'[^']+'", tail), f"{filename}: missing table COMMENT"
    assert "ENGINE=" not in tail.upper(), f"{filename}: omit ENGINE= for OceanBase dialect"

    for col_name, decl in columns.items():
        assert re.search(r"COMMENT\s+'[^']+'", decl), (
            f"{filename}: column `{col_name}` missing COMMENT"
        )
        col_type = decl.split()[0].lower().split("(")[0]
        assert col_type not in _FORBIDDEN_TYPES, (
            f"{filename}: column `{col_name}` uses forbidden type `{col_type}`"
        )
        if col_type == "timestamp":
            lowered = decl.lower()
            explicitly_nullable = re.search(r"(?<!not )\bnull\b", lowered) is not None
            assert "default" in lowered or explicitly_nullable, (
                f"{filename}: timestamp column `{col_name}` needs explicit DEFAULT or NULL"
            )

    for idx_line in secondary_indexes:
        assert re.search(r"\bGLOBAL\b", idx_line), (
            f"{filename}: secondary index missing GLOBAL modifier: {idx_line}"
        )
