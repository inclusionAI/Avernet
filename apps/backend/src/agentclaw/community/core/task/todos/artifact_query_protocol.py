"""Service API contract for runtime-aware Todo artifact reads."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactDownload,
    TodoArtifactRecord,
)
from agentclaw.community.core.task.todos.source_models import TodoSourceSnapshot


@runtime_checkable
class TodoArtifactQueryServiceProtocol(Protocol):
    """List and read artifacts from the runtime that owns the Todo."""

    @abstractmethod
    async def list_artifacts(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
        include_history: bool = False,
    ) -> tuple[TodoArtifactRecord, ...]: ...

    @abstractmethod
    async def list_artifacts_for_execution(
        self,
        *,
        todo_id: str,
        todo_execution_id: str,
        execution_token: str,
        include_history: bool = False,
    ) -> tuple[TodoArtifactRecord, ...]:
        """List artifacts authorized by the active Todo execution credential."""
        ...

    @abstractmethod
    async def get_source(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoSourceSnapshot:
        """Read source metadata after applying the actor's Todo visibility."""
        ...

    @abstractmethod
    async def get_source_for_execution(
        self,
        *,
        todo_id: str,
        todo_execution_id: str,
        execution_token: str,
    ) -> TodoSourceSnapshot:
        """Read source metadata authorized by the active execution credential."""
        ...

    @abstractmethod
    async def read_file(
        self,
        *,
        todo_id: str,
        artifact_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoArtifactDownload:
        """Read one file artifact through the owning runtime."""
        ...

    @abstractmethod
    async def read_file_for_execution(
        self,
        *,
        todo_id: str,
        artifact_id: str,
        todo_execution_id: str,
        execution_token: str,
    ) -> TodoArtifactDownload:
        """Read one file authorized by the active Todo execution credential."""
        ...
