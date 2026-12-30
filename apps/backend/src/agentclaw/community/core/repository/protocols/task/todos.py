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
        TodoMode,
        TodoStatus,
    )
    from agentclaw.community.core.task.todos.source_models import TodoSourceInput
    from agentclaw.community.core.task.todos.stage_models import (
        TodoParticipantBinding,
        TodoStageRecord,
        TodoStageStatus,
    )
    from agentclaw.community.core.task.todos.stage_outcome_models import (
        TodoStageOutcome,
    )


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
        mode: TodoMode = ...,
    ) -> TodoRecord: ...

    @abstractmethod
    def create_todo_with_stages(
        self,
        *,
        record: TodoRecord,
        participant_bindings: tuple[TodoParticipantBinding, ...],
        stages: tuple[TodoStageRecord, ...],
        source: TodoSourceInput | None = None,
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
        owner_id: str | None = None,
        related_user_id: str | None = None,
        follower_user_id: str | None = None,
        page: int,
        page_size: int,
    ) -> TodoPage:
        """Return a database-filtered page of persisted product Todos.

        ``owner_id`` keeps its original meaning (owner binding only).
        ``related_user_id`` matches owner binding OR an active follower row.
        ``follower_user_id`` matches active follower rows only. Every list view
        is ordered by last business update time, newest first, with the
        database row ID as a stable tie-breaker for pagination.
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
        """Count all in_progress rows for the scoped team.

        Includes all revisions and Spaces sharing the template_id within the
        current tenant/environment, regardless of Product runtime binding.
        pending_action rows are compensated by the scheduler but do not
        consume admission capacity.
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
    def list_platform_auto_product_todos_by_statuses(
        self,
        *,
        statuses: tuple[TodoStatus, ...],
        limit: int,
        excluded_todo_ids: tuple[str, ...] = (),
    ) -> tuple[TodoRecord, ...]:
        """Return Product-bound delegated Todos in this tick-local scan."""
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
    def get_imported_source_item_ids(
        self,
        *,
        space_id: int,
        source_type: str,
        source_item_ids: tuple[str, ...],
    ) -> set[str]:
        """Return source item IDs already bound in the requested Space."""
        ...

    @abstractmethod
    def get_completed_at_by_todo_ids(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, datetime]:
        """Return the latest completed stage time for each requested Todo."""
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
    def project_product_state(
        self,
        *,
        todo_id: str,
        expected_status: TodoStatus,
        new_status: TodoStatus,
        pending_action_kind: str | None,
        state_reason: str | None,
    ) -> TodoRecord:
        """Atomically project runtime status and its Human-facing reason."""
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
    def apply_stage_outcome(self, *, outcome: TodoStageOutcome) -> TodoRecord:
        """Atomically apply one stage outcome to the stage and Todo projection."""
        ...

    @abstractmethod
    def upsert_platform_auto_stages(
        self, *, todo_id: str, stages: tuple[TodoStageRecord, ...]
    ) -> tuple[TodoStageRecord, ...]:
        """Idempotently materialize DSL stage identity rows for one Todo."""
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
