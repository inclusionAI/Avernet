"""Service API contract for product-level Todo creation."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.models import TodoRecord
    from agentclaw.community.core.task.todos.product_creation_models import (
        EnsureProductColletResult,
        TodoDimaImportItem,
        TodoDimaImportResult,
        TodoExecutorSelection,
        TodoOwnerInput,
    )
    from agentclaw.community.core.task.todos.source_models import TodoSourceInput
    from agentclaw.community.core.task.todos.todo_import_models import (
        TodoImportOutcome,
        TodoImportTriggerContext,
    )


@runtime_checkable
class TodoProductCreationServiceProtocol(Protocol):
    """Create a Todo from one product executor without exposing Template names."""

    @abstractmethod
    def create_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        title: str,
        description: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        source: TodoSourceInput | None = None,
        env: str | None = None,
    ) -> TodoRecord: ...

    @abstractmethod
    def import_todo(
        self,
        *,
        space_id: int,
        actor_id: str,
        title: str,
        description: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        source: TodoSourceInput,
        trigger: TodoImportTriggerContext,
        env: str | None = None,
    ) -> TodoImportOutcome:
        """Create or refresh one imported Todo through the single import path."""
        ...

    @abstractmethod
    def record_import_failure(
        self,
        *,
        space_id: int,
        source: TodoSourceInput,
        trigger: TodoImportTriggerContext,
        detail: str,
    ) -> None:
        """Best-effort audit for a failed import attempt."""
        ...

    @abstractmethod
    async def import_dima_todos(
        self,
        *,
        space_id: int,
        actor_id: str,
        executor: TodoExecutorSelection,
        owner: TodoOwnerInput,
        items: tuple[TodoDimaImportItem, ...],
        env: str | None = None,
    ) -> tuple[TodoDimaImportResult, ...]: ...

    @abstractmethod
    async def ensure_product_collet(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> EnsureProductColletResult: ...

    @abstractmethod
    async def start_product_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoRecord: ...
