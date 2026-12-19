"""Repository contract for cross-run incremental task analysis indices."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class TaskIndexRecord:
    task_key: str
    app: str
    source_namespace: str
    external_id: str
    last_completed_fingerprint: str | None
    last_run_id: str | None
    judge_artifact_uri: str | None
    attempt_status: str
    attempt_fingerprint: str | None
    attempt_reason: str | None = None
    retry_when: str | None = None


@runtime_checkable
class EvolutionTaskIndexRepositoryProtocol(Protocol):
    """Exports and transactionally merges ``analyses/index`` snapshots per scope."""

    @abstractmethod
    def export_analyses_index(self, scope: str) -> dict[str, Any]: ...

    @abstractmethod
    def merge_analyses_index(
        self,
        scope: str,
        run_id: str,
        index_doc: dict[str, Any],
        *,
        artifact_prefix: str = "",
    ) -> int: ...

    @abstractmethod
    def list_by_scope(self, scope: str) -> list[TaskIndexRecord]: ...
