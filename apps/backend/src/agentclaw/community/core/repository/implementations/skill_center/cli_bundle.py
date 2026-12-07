"""Database-backed CLI bundle pointers shared across deployment profiles."""

from __future__ import annotations

import json
from datetime import timezone

from sqlalchemy import delete, func, select
from sqlalchemy.dialects import mysql, postgresql, sqlite

from agentclaw.community.core.repository.implementations.skill_center.cli_bundle_model import (
    CLI_BUNDLE_SCOPE_COLUMNS,
    BotCliBundle,
)
from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord
from agentclaw.community.core.repository.protocols.cli_bundle import (
    CliBundleRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


def _scope(
    tenant: str, env: str, bot_pk: int, stage: str, platform_key: str
) -> dict[str, str | int]:
    return dict(
        zip(
            CLI_BUNDLE_SCOPE_COLUMNS, (tenant, env, bot_pk, stage.upper(), platform_key)
        )
    )


class CliBundleRepository(CliBundleRepositoryProtocol):
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def get(
        self, tenant: str, env: str, bot_pk: int, stage: str, platform_key: str
    ) -> CliBundleRecord | None:
        with self._db.orm_session() as session:
            row = session.scalars(
                select(BotCliBundle).filter_by(
                    **_scope(tenant, env, bot_pk, stage, platform_key)
                )
            ).one_or_none()
            if row is None:
                return None
            return CliBundleRecord(
                tenant=row.avernet_tenant,
                env=row.env,
                bot_pk=row.bot_pk,
                stage=row.stage,
                platform_key=row.platform_key,
                bundle_sha256=row.bundle_sha256,
                oss_key=row.oss_key,
                compression=row.compression,
                size_bytes=row.size_bytes,
                cli_codes=tuple(json.loads(row.cli_codes_json)),
                bundled_at=row.gmt_modified.replace(tzinfo=timezone.utc),
            )

    def upsert(self, record: CliBundleRecord) -> None:
        scope = _scope(
            record.tenant, record.env, record.bot_pk, record.stage, record.platform_key
        )
        data = dict(
            bundle_sha256=record.bundle_sha256,
            oss_key=record.oss_key,
            compression=record.compression,
            size_bytes=record.size_bytes,
            cli_codes_json=json.dumps(record.cli_codes),
        )
        updates = dict(data, gmt_modified=func.now())
        with self._db.transactional_orm_session() as session:
            dialect = session.get_bind().dialect.name
            if dialect in ("sqlite", "postgresql"):
                insert = sqlite.insert if dialect == "sqlite" else postgresql.insert
                statement = insert(BotCliBundle).values(**scope, **data)
                session.execute(
                    statement.on_conflict_do_update(
                        index_elements=CLI_BUNDLE_SCOPE_COLUMNS,
                        set_=updates,
                    )
                )
            else:
                statement = mysql.insert(BotCliBundle).values(**scope, **data)
                session.execute(statement.on_duplicate_key_update(**updates))

    def delete(
        self, tenant: str, env: str, bot_pk: int, stage: str, platform_key: str
    ) -> bool:
        with self._db.transactional_orm_session() as session:
            result = session.execute(
                delete(BotCliBundle).filter_by(
                    **_scope(tenant, env, bot_pk, stage, platform_key)
                )
            )
            return result.rowcount > 0
