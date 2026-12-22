"""Stable local models for product-level Todo user-action metrics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


MAX_TODO_USER_ACTION_EVENT_ID_LENGTH = 128


class TodoUserActionEventName(StrEnum):
    """The bounded set of product actions measured for daily PV/UV."""

    LIST_VIEW = "todo_list_view"
    DETAIL_VIEW = "todo_detail_view"
    SEARCH = "todo_search"
    CREATE_MANUAL = "todo_create_manual"
    CREATE_FROM_DIMA = "todo_create_from_dima"


@dataclass(frozen=True)
class TodoUserActionEventRecord:
    """One successful product action performed by an authenticated Human."""

    event_id: str
    event_name: TodoUserActionEventName
    actor_id: str
    space_id: int | None
    todo_id: str | None
    occurred_at: datetime
    stat_date: date


@dataclass(frozen=True)
class TodoUserActionEventAppendResult:
    """Idempotency outcome for one append-only metrics event."""

    event: TodoUserActionEventRecord
    created: bool


__all__ = [
    "MAX_TODO_USER_ACTION_EVENT_ID_LENGTH",
    "TodoUserActionEventAppendResult",
    "TodoUserActionEventName",
    "TodoUserActionEventRecord",
]
