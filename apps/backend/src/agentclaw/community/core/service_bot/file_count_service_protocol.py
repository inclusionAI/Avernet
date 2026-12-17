"""Owning contract for authorized current-instance directory counting."""
from typing import Any, Protocol, runtime_checkable
from agentclaw.community.kernel.file_count import FileCountBuildPolicy, FileCountQuery


@runtime_checkable
class FileCountServiceProtocol(Protocol):
    async def query(
        self, query: FileCountQuery, operator_id: str, *, is_admin: bool,
    ) -> dict[str, Any]: ...

    async def draft_defaults(
        self, query: FileCountQuery, operator_id: str, owner_id: str, policy: FileCountBuildPolicy,
    ) -> list[str] | None: ...
