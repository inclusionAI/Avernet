"""Repository contract for frozen and rolling Benchmark baselines."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class BaselineRecord:
    baseline_id: str
    scope: str
    status: str  # active | provisional | stale | retired
    source_run_id: str
    conditions_sha256: str
    scheduled: int
    scored: int
    resolved: int
    unknown: int
    baseline_artifact_uri: str
    target_revision: str | None = None
    target_meta: dict[str, Any] | None = None
    bundle_sha256: str | None = None
    knowledge_overlay_sha256: str | None = None
    provisional_reason: str | None = None


@runtime_checkable
class EvolutionBaselineRepositoryProtocol(Protocol):
    @abstractmethod
    def get_active(self, scope: str) -> BaselineRecord | None: ...

    @abstractmethod
    def get(self, scope: str, baseline_id: str) -> BaselineRecord | None: ...

    @abstractmethod
    def record_baseline(self, record: BaselineRecord) -> BaselineRecord: ...

    @abstractmethod
    def activate(self, scope: str, baseline_id: str) -> BaselineRecord: ...

    @abstractmethod
    def mark_stale(
        self, scope: str, baseline_id: str, reason: str
    ) -> BaselineRecord: ...

    @abstractmethod
    def list_by_scope(self, scope: str) -> list[BaselineRecord]: ...
