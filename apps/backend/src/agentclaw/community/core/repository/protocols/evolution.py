"""Atomic immutable release storage, partitioned by environment and tenant."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from agentclaw.community.core.evolution_catalog.protocols import ReleaseKind


class EvolutionReleaseRepositoryProtocol(Protocol):
    @abstractmethod
    def insert(self, env: str, tenant: str, release: dict[str, Any]) -> bool:
        """True for a new release; False for an exact replay; conflict otherwise."""
        ...

    @abstractmethod
    def registrations(
        self, env: str, tenant: str, kind: ReleaseKind
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def lookup(
        self, env: str, tenant: str, kind: ReleaseKind, plugin_id: str, version: str
    ) -> dict[str, Any] | None: ...


class EvolutionBindingRepositoryProtocol(Protocol):
    @abstractmethod
    def get(
        self, env: str, tenant: str, entity: str, bot: str
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def replace(
        self,
        env: str,
        tenant: str,
        entity: str,
        bot: str,
        actor: str,
        etag: str,
        payload: dict[str, Any],
    ) -> str: ...
