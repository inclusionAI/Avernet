"""HTTP schemas for user-initiated Todo usage PV/UV statistics."""

from __future__ import annotations

import datetime as dt
from datetime import date

from pydantic import BaseModel, Field, field_validator

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.usage_stats_models import (
    DEFAULT_USAGE_DIMENSIONS,
    MAX_USAGE_CLIENT_EVENT_ID_LENGTH,
    MAX_USAGE_TODO_ID_LENGTH,
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventRecord,
    TodoUsageQueryResult,
    TodoUsageStat,
    canonicalize_usage_dimensions,
)


_DIMENSION_ALIASES = {
    "date": TodoUsageDimension.DATE,
    "action": TodoUsageDimension.ACTION,
    "action_type": TodoUsageDimension.ACTION,
    "space": TodoUsageDimension.SPACE,
    "space_id": TodoUsageDimension.SPACE,
    "todo": TodoUsageDimension.TODO,
    "todo_id": TodoUsageDimension.TODO,
}


def parse_usage_dimensions(raw: str | None) -> tuple[TodoUsageDimension, ...]:
    """Parse the comma-separated ``group_by`` query value.

    ``None`` selects the default date+action view. An explicitly empty value
    selects no grouping, i.e. the single module-level summary bucket.
    """

    if raw is None:
        return DEFAULT_USAGE_DIMENSIONS
    value = raw.strip()
    if not value:
        return ()
    dimensions: list[TodoUsageDimension] = []
    for token in value.split(","):
        key = token.strip().lower()
        if not key:
            continue
        dimension = _DIMENSION_ALIASES.get(key)
        if dimension is None:
            allowed = ", ".join(sorted(_DIMENSION_ALIASES))
            raise ValidationError(
                f"unknown group_by dimension {token!r}; allowed: {allowed}"
            )
        if dimension not in dimensions:
            dimensions.append(dimension)
    return canonicalize_usage_dimensions(dimensions)


class RecordTodoUsageEventRequest(BaseModel):
    """One explicit user action emitted by the Todo workbench frontend."""

    action: TodoUsageAction = Field(
        description="User-initiated behaviour: list_view, detail_view, search, create or dima_import."
    )
    space_id: int = Field(gt=0, description="Product Space where the action happened.")
    todo_id: str | None = Field(
        default=None,
        max_length=MAX_USAGE_TODO_ID_LENGTH,
        description="Todo identifier, required for detail_view.",
    )
    client_event_id: str | None = Field(
        default=None,
        max_length=MAX_USAGE_CLIENT_EVENT_ID_LENGTH,
        description="Frontend-generated idempotency key for retries and double clicks.",
    )

    @field_validator("todo_id", "client_event_id")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class TodoUsageEventResponse(BaseModel):
    """The persisted fact; returning it makes retries observable."""

    event_id: str = Field(description="Server-generated usage event identifier.")
    action: TodoUsageAction = Field(
        description="Recorded user-initiated behaviour."
    )
    space_id: int = Field(description="Product Space where the action happened.")
    todo_id: str | None = Field(
        default=None,
        description="Todo identifier for detail_view; null for other actions.",
    )
    event_date: date = Field(
        description="Business natural day (Asia/Shanghai) used by PV/UV."
    )

    @classmethod
    def from_record(cls, record: TodoUsageEventRecord) -> "TodoUsageEventResponse":
        return cls(
            event_id=record.event_id,
            action=record.action,
            space_id=record.space_id,
            todo_id=record.todo_id,
            event_date=record.event_date,
        )


class TodoUsageTotalsResponse(BaseModel):
    """Module-level PV/UV under the query filters."""

    pv: int = Field(description="Total number of matching user actions.")
    uv: int = Field(description="Distinct users who performed them.")


class TodoUsageStatResponse(BaseModel):
    """One dimensional bucket; dimensions that were not grouped stay null."""

    date: dt.date | None = Field(
        default=None,
        description="Bucket natural day when date is grouped; null otherwise.",
    )
    action: TodoUsageAction | None = Field(
        default=None,
        description="Bucket behaviour when action is grouped; null otherwise.",
    )
    space_id: int | None = Field(
        default=None,
        description="Bucket Space when space is grouped; null otherwise.",
    )
    todo_id: str | None = Field(
        default=None,
        description="Bucket Todo when todo is grouped; null otherwise.",
    )
    pv: int = Field(description="Number of matching user actions in this bucket.")
    uv: int = Field(description="Distinct users who performed them in this bucket.")

    @classmethod
    def from_record(cls, record: TodoUsageStat) -> "TodoUsageStatResponse":
        return cls(
            date=record.event_date,
            action=record.action,
            space_id=record.space_id,
            todo_id=record.todo_id,
            pv=record.pv,
            uv=record.uv,
        )


class TodoUsageStatsResponse(BaseModel):
    """Aggregate result for date/action/space/todo/module dimensions."""

    date_from: date = Field(
        description="First natural day (inclusive) covered by the query."
    )
    date_to: date = Field(
        description="Last natural day (inclusive) covered by the query."
    )
    group_by: list[str] = Field(
        description="Canonical dimension order used for the returned buckets."
    )
    totals: TodoUsageTotalsResponse = Field(
        description="Module-level PV/UV under the same filters."
    )
    buckets: list[TodoUsageStatResponse] = Field(
        description="Dimensional PV/UV buckets requested by group_by."
    )

    @classmethod
    def from_result(
        cls,
        result: TodoUsageQueryResult,
        *,
        date_from: date,
        date_to: date,
        dimensions: tuple[TodoUsageDimension, ...],
    ) -> "TodoUsageStatsResponse":
        return cls(
            date_from=date_from,
            date_to=date_to,
            group_by=[dimension.value for dimension in dimensions],
            totals=TodoUsageTotalsResponse(pv=result.total_pv, uv=result.total_uv),
            buckets=[TodoUsageStatResponse.from_record(bucket) for bucket in result.buckets],
        )


__all__ = [
    "RecordTodoUsageEventRequest",
    "TodoUsageEventResponse",
    "TodoUsageStatResponse",
    "TodoUsageStatsResponse",
    "TodoUsageTotalsResponse",
    "parse_usage_dimensions",
]
