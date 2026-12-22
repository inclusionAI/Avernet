"""Owning contract for authorized current-instance directory counting."""
from typing import Any, Protocol, runtime_checkable
from agentclaw.community.kernel.file_count import FileCountPolicy, FileCountQuery


@runtime_checkable
class FileCountServiceProtocol(Protocol):
    async def prepare_draft(self, query: FileCountQuery, operator_id: str) -> FileCountPolicy: ...

    async def query(
        self, query: FileCountQuery, operator_id: str, *, is_admin: bool, policy: FileCountPolicy | None = None,
    ) -> dict[str, Any]: ...
