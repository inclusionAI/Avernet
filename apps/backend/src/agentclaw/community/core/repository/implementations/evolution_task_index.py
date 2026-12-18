"""SQL implementation of ``EvolutionTaskIndexRepositoryProtocol``."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from injector import inject

from agentclaw.community.core.evolution_runs.task_index_orm import (
    EvolutionTaskIndexModel as TaskIndexRow,
)
from agentclaw.community.core.evolution_runs.task_index_protocol import (
    EvolutionTaskIndexRepositoryProtocol,
    TaskIndexRecord,
)
from agentclaw.community.plugin_api.database import DatabasePlugin

_VALID_STATUSES = {"pending", "running", "failed", "needs-evidence", "completed"}


def _split_task_key(task_key: str) -> tuple[str, str, str]:
    parts = task_key.split("/")
    if len(parts) != 3 or any(not p or p in (".", "..") for p in parts):
        raise ValueError(
            f"invalid task_key format (expected app/namespace/external_id): {task_key!r}"
        )
    return parts[0], parts[1], parts[2]


def _to_record(row: TaskIndexRow) -> TaskIndexRecord:
    return TaskIndexRecord(
        task_key=row.task_key,
        app=row.app,
        source_namespace=row.source_namespace,
        external_id=row.external_id,
        last_completed_fingerprint=row.last_completed_fingerprint,
        last_run_id=row.last_run_id,
        judge_artifact_uri=row.judge_artifact_uri,
        attempt_status=row.attempt_status,
        attempt_fingerprint=row.attempt_fingerprint,
        attempt_reason=row.attempt_reason,
        retry_when=row.retry_when,
    )


class SqlEvolutionTaskIndexRepository(EvolutionTaskIndexRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self.db = db

    def list_by_scope(self, scope: str) -> list[TaskIndexRecord]:
        with self.db.orm_session() as session:
            rows = (
                session.query(TaskIndexRow)
                .filter_by(scope=scope)
                .order_by(TaskIndexRow.task_key.asc())
                .all()
            )
            return [_to_record(r) for r in rows]

    def export_analyses_index(self, scope: str) -> dict[str, Any]:
        tasks: dict[str, Any] = {}
        for rec in self.list_by_scope(scope):
            last_completed = (
                {
                    "evidence_fingerprint": rec.last_completed_fingerprint,
                    "run_id": rec.last_run_id,
                    "artifact": rec.judge_artifact_uri,
                }
                if rec.last_completed_fingerprint is not None
                else None
            )
            tasks[rec.task_key] = {
                "last_completed": last_completed,
                "attempt": {
                    "run_id": rec.last_run_id,
                    "evidence_fingerprint": rec.attempt_fingerprint,
                    "status": rec.attempt_status,
                    "reason": rec.attempt_reason,
                    "retry_when": rec.retry_when,
                },
            }
        return {"schema_version": 1, "fingerprint_version": 1, "tasks": tasks}

    def merge_analyses_index(
        self,
        scope: str,
        run_id: str,
        index_doc: dict[str, Any],
        *,
        artifact_prefix: str = "",
    ) -> int:
        if not isinstance(index_doc, dict) or index_doc.get("schema_version") != 1:
            raise ValueError("invalid analyses index schema_version")
        raw_tasks = index_doc.get("tasks")
        if not isinstance(raw_tasks, dict):
            raise ValueError("analyses index tasks must be a mapping")

        prefix = artifact_prefix.rstrip("/")
        # The strategy echoes the full input snapshot, including prior runs' URIs.
        # Never let a stale snapshot overwrite another run's attempts.
        current = {}
        for task_key, entry in raw_tasks.items():
            if not isinstance(entry, dict):
                raise ValueError(f"invalid task index entry for {task_key!r}")
            attempt = entry.get("attempt") or {}
            completed = entry.get("last_completed") or {}
            if not isinstance(attempt, dict) or not isinstance(completed, dict):
                raise ValueError(f"invalid task index entry for {task_key!r}")
            # An exported first failure has an explicit null ID. Only legacy
            # entries with no run_id field at all inherit the current run.
            if attempt.get("run_id", completed.get("run_id", run_id)) == run_id:
                current[task_key] = entry
        if not current:
            return 0
        updated = 0
        with self.db.transactional_orm_session() as session:
            existing = {
                row.task_key: row
                for row in session.query(TaskIndexRow)
                .filter_by(scope=scope)
                .filter(TaskIndexRow.task_key.in_(current.keys()))
                .order_by(TaskIndexRow.task_key)
                .with_for_update()
                .all()
            }
            for task_key, entry in sorted(current.items()):
                app, source_namespace, external_id = _split_task_key(task_key)
                attempt = entry.get("attempt") or {}
                last_completed = entry.get("last_completed")
                if isinstance(last_completed, dict) and last_completed.get(
                    "run_id"
                ) not in (None, run_id):
                    last_completed = None
                status = str(
                    attempt.get("status")
                    or ("completed" if last_completed else "pending")
                )
                if status not in _VALID_STATUSES:
                    raise ValueError(
                        f"invalid attempt_status {status!r} for {task_key!r}"
                    )

                completed_fp = (
                    str(last_completed["evidence_fingerprint"])
                    if isinstance(last_completed, dict)
                    and last_completed.get("evidence_fingerprint")
                    else None
                )
                completed_run = (
                    str(last_completed.get("run_id") or run_id)
                    if isinstance(last_completed, dict) and completed_fp is not None
                    else None
                )
                raw_artifact = (
                    str(last_completed["artifact"]).lstrip("/")
                    if isinstance(last_completed, dict)
                    and last_completed.get("artifact")
                    else None
                )
                artifact_uri = (
                    f"{prefix}/{raw_artifact}"
                    if (
                        raw_artifact
                        and prefix
                        and not raw_artifact.startswith(prefix + "/")
                    )
                    else raw_artifact
                )
                attempt_fp = (
                    str(attempt["evidence_fingerprint"])
                    if attempt.get("evidence_fingerprint")
                    else completed_fp
                )

                row = existing.get(task_key)
                if row is None:
                    row = TaskIndexRow(
                        id=uuid4().hex,
                        scope=scope,
                        task_key=task_key,
                        app=app,
                        source_namespace=source_namespace,
                        external_id=external_id,
                        last_completed_fingerprint=completed_fp,
                        last_run_id=completed_run,
                        judge_artifact_uri=artifact_uri,
                        attempt_status=status,
                        attempt_fingerprint=attempt_fp,
                        attempt_reason=str(attempt["reason"])[:512]
                        if attempt.get("reason")
                        else None,
                        retry_when=str(attempt["retry_when"])[:256]
                        if attempt.get("retry_when")
                        else None,
                    )
                    session.add(row)
                else:
                    # Preserve previously completed fingerprint when a subsequent attempt fails.
                    if completed_fp is not None:
                        row.last_completed_fingerprint = completed_fp
                        row.last_run_id = completed_run
                        if artifact_uri is not None:
                            row.judge_artifact_uri = artifact_uri
                    row.attempt_status = status
                    row.attempt_fingerprint = attempt_fp
                    row.attempt_reason = (
                        str(attempt["reason"])[:512] if attempt.get("reason") else None
                    )
                    row.retry_when = (
                        str(attempt["retry_when"])[:256]
                        if attempt.get("retry_when")
                        else None
                    )
                updated += 1
        return updated
