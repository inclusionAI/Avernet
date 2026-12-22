"""Service API for mutating current published runtime ignore rules."""

from agentclaw.community.kernel.file_count import FileCountPolicy
from typing import Any, Protocol
from agentclaw.community.kernel.publish_ignore import (
    PublishIgnoreCommand,
    PublishIgnoreError,
    PublishIgnoreQuery,
)

__all__ = ["PublishIgnoreCommand", "PublishIgnoreError", "PublishIgnoreQuery", "PublishIgnoreServiceProtocol"]


class PublishIgnoreServiceProtocol(Protocol):
    async def draft_symlinks(
        self, query: PublishIgnoreQuery, policy: FileCountPolicy, operator_id: str, *,
        progress: list[dict[str, Any]],
    ) -> dict[str, Any]: ...

    async def symlinks(
        self, query: PublishIgnoreQuery, version: int, operator_id: str, *, is_admin: bool,
        progress: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...

    async def query(
        self, query: PublishIgnoreQuery, operator_id: str, *, is_admin: bool,
    ) -> dict[str, Any]: ...

    async def change(
        self,
        command: PublishIgnoreCommand,
        operator_id: str,
        *,
        is_admin: bool,
    ) -> dict[str, Any]: ...
