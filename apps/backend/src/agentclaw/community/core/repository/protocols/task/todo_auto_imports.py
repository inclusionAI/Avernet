"""Persistence contract for automatic Dima import rules and checkpoints."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.auto_import_models import (
        TodoAutoImportCheckpoint,
        TodoAutoImportProgressRecord,
        TodoAutoImportRuleRecord,
        TodoAutoImportRuleStatus,
        TodoAutoImportScheduleType,
        TodoAutoImportTriggerStatus,
    )


@runtime_checkable
class TodoAutoImportRepositoryProtocol(Protocol):
    @abstractmethod
    def create_rule(
        self,
        *,
        space_id: int,
        name: str,
        source_container_ids: tuple[str, ...],
        filter_text: str,
        bot_id: str,
        scheduler_bot_id: str,
        trigger_interval_seconds: int,
        schedule_type: TodoAutoImportScheduleType,
        cron_expression: str,
        timeout_secs: int,
        created_by: str,
    ) -> TodoAutoImportRuleRecord: ...

    @abstractmethod
    def get_rule(self, *, rule_id: str) -> TodoAutoImportRuleRecord: ...

    @abstractmethod
    def get_owned_rule(
        self, *, rule_id: str, created_by: str
    ) -> TodoAutoImportRuleRecord: ...

    @abstractmethod
    def list_rules(
        self,
        *,
        created_by: str,
        space_id: int | None = None,
        status: TodoAutoImportRuleStatus | None = None,
    ) -> tuple[TodoAutoImportRuleRecord, ...]: ...

    @abstractmethod
    def list_active_rules(
        self,
        *,
        space_id: int | None = None,
    ) -> tuple[TodoAutoImportRuleRecord, ...]: ...

    @abstractmethod
    def list_due_rules(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> tuple[TodoAutoImportRuleRecord, ...]: ...

    @abstractmethod
    def mark_trigger_result(
        self,
        *,
        rule_id: str,
        triggered_at: datetime,
        status: TodoAutoImportTriggerStatus,
    ) -> TodoAutoImportRuleRecord: ...

    @abstractmethod
    def complete_scan(
        self,
        *,
        rule_id: str,
        cursor_updated_at: datetime,
    ) -> TodoAutoImportRuleRecord: ...

    @abstractmethod
    def update_rule(
        self,
        *,
        rule_id: str,
        created_by: str,
        name: str | None = None,
        source_container_ids: tuple[str, ...] | None = None,
        filter_text: str | None = None,
        bot_id: str | None = None,
        scheduler_bot_id: str | None = None,
        trigger_interval_seconds: int | None = None,
        schedule_type: TodoAutoImportScheduleType | None = None,
        cron_expression: str | None = None,
        timeout_secs: int | None = None,
        status: TodoAutoImportRuleStatus | None = None,
    ) -> TodoAutoImportRuleRecord: ...

    @abstractmethod
    def record_checkpoint(
        self,
        *,
        rule_id: str,
        checkpoint: TodoAutoImportCheckpoint,
    ) -> TodoAutoImportProgressRecord: ...

    @abstractmethod
    def list_progress(
        self,
        *,
        rule_id: str,
        source_container_id: str | None = None,
        source_item_id: str | None = None,
        source_updated_at: datetime | None = None,
        limit: int = 100,
    ) -> tuple[TodoAutoImportProgressRecord, ...]: ...
