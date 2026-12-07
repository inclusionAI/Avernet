"""Persistence contract for current managed CLI bundle pointers."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord


class CliBundleRepositoryProtocol(Protocol):
    @abstractmethod
    def get(
        self, tenant: str, env: str, bot_pk: int, stage: str, platform_key: str
    ) -> CliBundleRecord | None: ...

    @abstractmethod
    def upsert(self, record: CliBundleRecord) -> None: ...

    @abstractmethod
    def delete(
        self, tenant: str, env: str, bot_pk: int, stage: str, platform_key: str
    ) -> bool: ...
