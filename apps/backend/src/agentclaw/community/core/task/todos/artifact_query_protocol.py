"""Service API contract for runtime-aware Todo artifact listing."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.artifact_models import TodoArtifactRecord


@runtime_checkable
class TodoArtifactQueryServiceProtocol(Protocol):
    """List artifacts from the runtime that owns the Todo."""

    @abstractmethod
    async def list_artifacts(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> tuple[TodoArtifactRecord, ...]: ...
