"""Persistence contract for A-owned Todo product records."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.models import (
        AcceptanceVerdict,
        TodoPage,
        TodoRecord,
        TodoStatus,
    )
    from agentclaw.community.core.task.todos.source_models import TodoSourceInput
    from agentclaw.community.core.task.todos.todo_import_models import (
        TodoImportAuditInput,
        TodoImportAuditRecord,
        TodoImportOutcome,
        TodoImportTriggerType,
    )
    from agentclaw.community.core.task.todos.stage_models import (
        TodoParticipantBinding,
        TodoStageRecord,
        TodoStageStatus,
    )
    from agentclaw.community.core.task.todos.stage_outcome_models import TodoStageOutcome


@runtime_checkable
class TodoRepositoryProtocol(Protocol):
    @abstractmethod
    def create_todo(
        self,
        *,
        space_id: int,
        title: str,
        description: str,
        bot_id: str | None,
        bot_name: str | None,
        created_by: str,
        source: TodoSourceInput | None = None,
        participant_bindings: tuple[TodoParticipantBinding, ...] = (),
        import_audit: TodoImportAuditInput | None = None,
    ) -> TodoRecord: ...

    @abstractmethod
    def create_todo_with_stages(
        self,
        *,
        record: TodoRecord,
        participant_bindings: tuple[TodoParticipantBinding, ...],
        stages: tuple[TodoStageRecord, ...],
        source: TodoSourceInput | None = None,
        import_audit: TodoImportAuditInput | None = None,
    ) -> TodoRecord:
        """Atomically persist a Todo, source binding, participants, and stages."""
        ...

    @abstractmethod
    def get_todo(self, *, todo_id: str) -> TodoRecord: ...

    @abstractmethod
    def list_todos(
        self,
        *,
        space_id: int,
        keyword: str | None,
        status: TodoStatus | None,
        bot_id: str | None,
        template_id: str | None = None,
        page: int,
        page_size: int,
        order_by_status: bool = True,
    ) -> TodoPage:
        """Return a database-filtered page of persisted product Todos.

        An unfiltered page follows the public six-state display order when
        ``order_by_status`` is enabled. A status-filtered page remains
        oldest-first within that state.
        """

        ...

    @abstractmethod
    def list_todos_by_status(
        self,
        *,
        status: TodoStatus,
        limit: int,
        excluded_template_ids: tuple[str, ...] = (),
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        """Return oldest-first rows, excluding teams/attempts before limiting.

        Exclusions are tick-local scheduler filters, not persisted queue state.
        Creation-time ties are ordered by the database row ID.
        """
        ...

    @abstractmethod
    def count_active_todos_by_template(self, *, template_id: str) -> int:
        """Count all in_progress + pending_action rows for the scoped team.

        Includes all revisions and Spaces sharing the template_id within the
        current tenant/environment, regardless of Product runtime binding.
        """
        ...

    @abstractmethod
    def list_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        """Return Product-bound Todos after tick-local exclusions and before limit."""
        ...

    @abstractmethod
    def bind_context_if_pending(
        self, *, todo_id: str, collab_context_id: str
    ) -> TodoRecord:
        """Attach a B Context only while the Todo remains pending."""
        ...

    @abstractmethod
    def get_source_binding(self, *, todo_id: str) -> TodoSourceInput | None:
        """Return one imported Todo's source snapshot."""
        ...

    @abstractmethod
    def get_source_bindings(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, TodoSourceInput]:
        """Return imported-source snapshots for the requested Todo IDs."""
        ...

    @abstractmethod
    def get_completed_at_by_todo_ids(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, datetime]:
        """Return the latest completed stage time for each requested Todo."""

    def get_source_binding_todo_id(
        self,
        *,
        space_id: int,
        source_type: str,
        source_item_id: str,
    ) -> str | None:
        """Return the Todo already bound to one stable source identity."""
        ...

    @abstractmethod
    def update_imported_todo(
        self,
        *,
        space_id: int,
        todo_id: str,
        title: str,
        description: str,
        owner_user_id: str,
        owner_user_name: str,
        source: TodoSourceInput,
        import_audit: TodoImportAuditInput,
    ) -> TodoImportOutcome:
        """Refresh one existing imported Todo and append its audit atomically."""
        ...

    @abstractmethod
    def record_import_failure(
        self,
        *,
        space_id: int,
        source: TodoSourceInput,
        import_audit: TodoImportAuditInput,
    ) -> None:
        """Best-effort audit of an import attempt that failed before commit."""
        ...

    @abstractmethod
    def list_import_audits(
        self,
        *,
        space_id: int,
        source_item_id: str | None = None,
        trigger_type: TodoImportTriggerType | None = None,
        imported_by: str | None = None,
        limit: int = 100,
    ) -> tuple[TodoImportAuditRecord, ...]:
        """Return import audit rows filtered by source, trigger, and operator."""
        ...

    @abstractmethod
    def bind_product_collet(
        self, *, todo_id: str, product_collet_id: int
    ) -> TodoRecord:
        """Bind the Product runtime Collet id with compare-and-set semantics."""
        ...

    @abstractmethod
    def transition_status(
        self,
        *,
        todo_id: str,
        expected_status: TodoStatus,
        new_status: TodoStatus,
    ) -> TodoRecord:
        """Compare and set the persisted product state under a row lock."""
        ...

    @abstractmethod
    def record_acceptance(
        self,
        *,
        todo_id: str,
        acceptance_id: str,
        verdict: AcceptanceVerdict,
        message: str,
        author_id: str,
    ) -> TodoRecord:
        """Atomically store the Human decision and resulting A state."""
        ...


    @abstractmethod
    def list_stages(self, *, todo_id: str) -> tuple[TodoStageRecord, ...]:
        """Return the fixed ordered stage timeline for one Todo."""
        ...

    @abstractmethod
    def apply_stage_outcome(
        self, *, outcome: TodoStageOutcome
    ) -> TodoRecord:
        """Atomically apply one stage outcome to the stage and Todo projection."""
        ...

    @abstractmethod
    def resume_todo(self, *, todo_id: str) -> TodoRecord:
        """Resume an interrupted or blocked Todo."""
        ...

    @abstractmethod
    def cancel_todo(self, *, todo_id: str, reason: str | None = None) -> TodoRecord:
        """Cancel a Todo under a row lock."""
        ...

    @abstractmethod
    def bind_stage_context(
        self, *, todo_id: str, stage_instance_id: str, collab_context_id: str
    ) -> TodoRecord:
        """Bind the runtime Context to the current stage and Todo."""
        ...

    @abstractmethod
    def transition_stage_status(
        self,
        *,
        todo_id: str,
        stage_instance_id: str,
        expected_status: TodoStageStatus,
        new_status: TodoStageStatus,
        collab_context_id: str | None = None,
        state_reason: str | None = None,
        requested_action: str | None = None,
        pending_action_kind: str | None = None,
    ) -> TodoStageRecord:
        """Compare-and-set one Todo stage under a row lock."""
        ...
