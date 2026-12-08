"""Let the database arbitrate races between CI retries on different replicas."""

import hashlib
import json
from typing import Any
from uuid import uuid4

from injector import inject
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.evolution_bindings.orm import EvolutionBindingModel
from agentclaw.community.core.evolution_bindings.protocols import (
    BindingPreconditionFailed,
)
from agentclaw.community.core.evolution_catalog.orm import EvolutionReleaseModel
from agentclaw.community.core.evolution_catalog.protocols import (
    ReleaseConflict,
    ReleaseKind,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
    EvolutionReleaseRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _key(*parts: str) -> str:
    return hashlib.sha256(_canonical(parts).encode()).hexdigest()


class EvolutionReleaseRepository(EvolutionReleaseRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin):
        self.db = db

    def insert(self, env: str, tenant: str, release: dict[str, Any]) -> bool:
        registration = release["registration"]
        scope = _key(env, tenant, release["kind"])
        key = _key(scope, registration["id"], registration["version"])
        try:
            with self.db.transactional_orm_session() as session:
                session.add(
                    EvolutionReleaseModel(
                        release_key=key,
                        scope_key=scope,
                        env=env,
                        avernet_tenant=tenant,
                        payload=release,
                    )
                )
                session.flush()
        except IntegrityError:
            with self.db.orm_session() as session:
                existing = session.get(EvolutionReleaseModel, key)
                if existing is None:
                    raise
                if _canonical(existing.payload) != _canonical(release):
                    raise ReleaseConflict from None
                return False
        return True

    def registrations(
        self, env: str, tenant: str, kind: ReleaseKind
    ) -> list[dict[str, Any]]:
        with self.db.orm_session() as session:
            rows = session.query(EvolutionReleaseModel.payload).filter_by(
                scope_key=_key(env, tenant, kind)
            )
            return [payload["registration"] for (payload,) in rows]

    def lookup(
        self, env: str, tenant: str, kind: ReleaseKind, plugin_id: str, version: str
    ) -> dict[str, Any] | None:
        key = _key(_key(env, tenant, kind), plugin_id, version)
        with self.db.orm_session() as session:
            row = session.get(EvolutionReleaseModel, key)
            return None if row is None else row.payload["registration"]


class EvolutionBindingRepository(EvolutionBindingRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin):
        self.db = db

    def get(
        self, env: str, tenant: str, entity: str, bot: str
    ) -> dict[str, Any] | None:
        with self.db.orm_session() as session:
            row = session.get(EvolutionBindingModel, _key(env, tenant, entity, bot))
            return None if row is None else {**row.payload, "etag": row.etag}

    def replace(
        self,
        env: str,
        tenant: str,
        entity: str,
        bot: str,
        actor: str,
        etag: str,
        payload: dict[str, Any],
    ) -> str:
        key = _key(env, tenant, entity, bot)
        version = uuid4().hex  # fresh even when reverting to an earlier document
        values = dict(etag=version, updated_by=actor, payload=payload)
        try:
            with self.db.transactional_orm_session() as session:
                if not etag:
                    session.add(EvolutionBindingModel(scope_key=key, **values))
                    session.flush()
                elif (
                    session.query(EvolutionBindingModel)
                    .filter_by(scope_key=key, etag=etag)
                    .update(values)
                    != 1
                ):
                    raise BindingPreconditionFailed
        except IntegrityError:
            if not etag and self.get(env, tenant, entity, bot) is not None:
                raise BindingPreconditionFailed from None
            raise
        return version
