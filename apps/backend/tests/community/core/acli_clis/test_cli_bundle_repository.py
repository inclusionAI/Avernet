"""SQLite schema bootstrap and CLI bundle pointer persistence."""

from dataclasses import replace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.repository.implementations.skill_center.cli_bundle import (
    CliBundleRepository,
)
from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord
from agentclaw.community.plugin_api.database import DatabasePlugin

SCOPE = ("tenant-one", "test", 12, "DRAFT", "linux-amd64")


@pytest.mark.asyncio
async def test_upsert_is_unique_and_delete_is_scoped(test_injector):
    db = test_injector.get(DatabasePlugin)
    await db.bootstrap()
    repo = CliBundleRepository(db)
    record = CliBundleRecord(
        *SCOPE,
        bundle_sha256="a" * 64,
        oss_key="cli-bundles/test/12/a.tar.gz",
        compression="gzip",
        size_bytes=12,
        cli_codes=("z", "a", "z"),
    )
    assert repo.get(*SCOPE) is None
    repo.upsert(record)
    assert repo.get(*SCOPE) == replace(record, cli_codes=("a", "z"))

    updated = replace(record, bundle_sha256="b" * 64, oss_key="next", size_bytes=4)
    other = replace(record, tenant="tenant-two")
    repo.upsert(updated)
    repo.upsert(other)
    assert repo.get(*SCOPE) == updated

    with pytest.raises(IntegrityError), db.transactional_orm_session() as session:
        session.execute(
            text("""
            INSERT INTO ac_bot_cli_bundle
                (avernet_tenant, env, bot_pk, stage, platform_key, bundle_sha256, oss_key, cli_codes_json)
            SELECT avernet_tenant, env, bot_pk, stage, platform_key, bundle_sha256, oss_key, cli_codes_json
            FROM ac_bot_cli_bundle WHERE avernet_tenant = 'tenant-one'
        """)
        )

    assert repo.delete(*SCOPE) is True
    assert repo.delete(*SCOPE) is False
    assert repo.get(*SCOPE) is None
    assert repo.get("tenant-two", *SCOPE[1:]) == other


def test_mysql_model_and_incremental_ddl_describe_the_same_bundle_table():
    from pathlib import Path

    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateIndex, CreateTable

    from agentclaw.community.core.repository.implementations.skill_center.cli_bundle_model import (
        BotCliBundle,
    )

    table = BotCliBundle.__table__
    ddl = (
        Path(__file__).parents[4]
        / "src/agentclaw/community/core/skill_center/sql"
        / "2026_12_07_managed_cli_bundle.sql"
    ).read_text()
    compiled = str(CreateTable(table).compile(dialect=mysql.dialect()))

    assert "AUTO_INCREMENT" in compiled
    for name in ("bot_pk", "size_bytes"):
        assert f"{name} BIGINT UNSIGNED" in compiled
        assert f"`{name}` BIGINT UNSIGNED" in ddl
    for column in table.columns:
        assert f"`{column.name}`" in ddl
    unique = "uk_tenant_env_bot_stage_platform"
    assert (
        f"CONSTRAINT {unique} UNIQUE (avernet_tenant, env, bot_pk, stage, platform_key)"
        in compiled
    )
    assert (
        f"UNIQUE KEY `{unique}` (`avernet_tenant`, `env`, `bot_pk`, `stage`, `platform_key`)"
        in ddl
    )
    assert "KEY `idx_bot_pk` (`bot_pk`)" in ddl
    index = next(index for index in table.indexes if index.name == "idx_bot_pk")
    assert "idx_bot_pk ON ac_bot_cli_bundle (bot_pk)" in str(
        CreateIndex(index).compile(dialect=mysql.dialect())
    )
