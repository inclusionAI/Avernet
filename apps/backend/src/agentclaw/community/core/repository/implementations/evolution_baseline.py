"""SQL implementation of ``EvolutionBaselineRepositoryProtocol``."""

from __future__ import annotations

from injector import inject

from agentclaw.community.core.evolution_runs.baseline_orm import (
    EvolutionBaselineModel as BaselineRow,
)
from agentclaw.community.core.evolution_runs.baseline_protocol import (
    BaselineRecord,
    EvolutionBaselineRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin

_VALID_STATUSES = {"active", "provisional", "stale", "retired"}


def _to_record(row: BaselineRow) -> BaselineRecord:
    return BaselineRecord(
        baseline_id=row.baseline_id,
        scope=row.scope,
        status=row.status,
        source_run_id=row.source_run_id,
        conditions_sha256=row.conditions_sha256,
        target_revision=row.target_revision,
        target_meta=row.target_meta,
        bundle_sha256=row.bundle_sha256,
        knowledge_overlay_sha256=row.knowledge_overlay_sha256,
        scheduled=row.scheduled,
        scored=row.scored,
        resolved=row.resolved,
        unknown=row.unknown,
        baseline_artifact_uri=row.baseline_artifact_uri,
        provisional_reason=row.provisional_reason,
    )


class SqlEvolutionBaselineRepository(EvolutionBaselineRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self.db = db

    def get_active(self, scope: str) -> BaselineRecord | None:
        with self.db.orm_session() as session:
            row = (
                session.query(BaselineRow)
                .filter_by(scope=scope, status="active")
                .order_by(BaselineRow.gmt_create.desc(), BaselineRow.baseline_id.desc())
                .first()
            )
            return _to_record(row) if row is not None else None

    def get(self, scope: str, baseline_id: str) -> BaselineRecord | None:
        with self.db.orm_session() as session:
            row = (
                session.query(BaselineRow)
                .filter_by(scope=scope, baseline_id=baseline_id)
                .one_or_none()
            )
            return _to_record(row) if row is not None else None

    def record_baseline(self, record: BaselineRecord) -> BaselineRecord:
        if record.status not in _VALID_STATUSES:
            raise ValueError(f"invalid baseline status: {record.status!r}")
        if record.status == "active" and (
            record.unknown != 0
            or record.scored != record.scheduled
            or record.scheduled <= 0
        ):
            raise ValueError(
                "active baseline requires scheduled > 0, scored == scheduled, and unknown == 0"
            )
        with self.db.transactional_orm_session() as session:
            if record.status == "active":
                session.query(BaselineRow).filter_by(
                    scope=record.scope, status="active"
                ).update({BaselineRow.status: "retired"}, synchronize_session=False)
            row = BaselineRow(
                baseline_id=record.baseline_id,
                scope=record.scope,
                status=record.status,
                source_run_id=record.source_run_id,
                conditions_sha256=record.conditions_sha256,
                target_revision=record.target_revision,
                target_meta=record.target_meta,
                bundle_sha256=record.bundle_sha256,
                knowledge_overlay_sha256=record.knowledge_overlay_sha256,
                scheduled=record.scheduled,
                scored=record.scored,
                resolved=record.resolved,
                unknown=record.unknown,
                baseline_artifact_uri=record.baseline_artifact_uri,
                provisional_reason=record.provisional_reason,
            )
            session.add(row)
            session.flush()
            return _to_record(row)

    def activate(self, scope: str, baseline_id: str) -> BaselineRecord:
        with self.db.transactional_orm_session() as session:
            row = (
                session.query(BaselineRow)
                .filter_by(scope=scope, baseline_id=baseline_id)
                .one_or_none()
            )
            if row is None:
                raise KeyError(f"baseline not found: {baseline_id}")
            if row.unknown != 0 or row.scored != row.scheduled or row.scheduled <= 0:
                raise ValueError(
                    "cannot activate incomplete baseline or baseline with unknown > 0"
                )
            session.query(BaselineRow).filter(
                BaselineRow.scope == scope,
                BaselineRow.status == "active",
                BaselineRow.baseline_id != baseline_id,
            ).update({BaselineRow.status: "retired"}, synchronize_session=False)
            row.status = "active"
            row.provisional_reason = None
            session.flush()
            return _to_record(row)

    def mark_stale(self, scope: str, baseline_id: str, reason: str) -> BaselineRecord:
        with self.db.transactional_orm_session() as session:
            row = (
                session.query(BaselineRow)
                .filter_by(scope=scope, baseline_id=baseline_id)
                .one_or_none()
            )
            if row is None:
                raise KeyError(f"baseline not found: {baseline_id}")
            row.status = "stale"
            row.provisional_reason = reason[:512]
            session.flush()
            return _to_record(row)

    def list_by_scope(self, scope: str) -> list[BaselineRecord]:
        with self.db.orm_session() as session:
            rows = (
                session.query(BaselineRow)
                .filter_by(scope=scope)
                .order_by(BaselineRow.gmt_create.desc(), BaselineRow.baseline_id.desc())
                .all()
            )
            return [_to_record(r) for r in rows]
