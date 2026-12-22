"""Stable models for user-initiated Todo usage PV/UV statistics.

Only explicit, user-initiated actions recorded through the usage-events endpoint
enter this domain. Automatic imports, schedulers, task runs, background polling
and failed operations never call that endpoint, so they cannot contribute PV/UV.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from typing import Any


MAX_USAGE_EVENT_ID_LENGTH = 64
MAX_USAGE_CLIENT_EVENT_ID_LENGTH = 128
MAX_USAGE_TODO_ID_LENGTH = 64
MAX_USAGE_USER_ID_LENGTH = 256
MAX_USAGE_QUERY_SPAN_DAYS = 366

# Product users read "today" in China Standard Time. A UTC day boundary would
# shift evening traffic into the previous day and break daily UV semantics.
BUSINESS_TIMEZONE = timezone(timedelta(hours=8))


def business_today() -> date:
    """Return the current natural day in the product's business timezone."""

    return datetime.now(timezone.utc).astimezone(BUSINESS_TIMEZONE).date()


class TodoUsageAction(StrEnum):
    """The five user-initiated Todo workbench behaviours in scope."""

    LIST_VIEW = "list_view"
    DETAIL_VIEW = "detail_view"
    SEARCH = "search"
    CREATE = "create"
    DIMA_IMPORT = "dima_import"

    __descriptions__ = {
        "list_view": "Entering one Space's Todo list (reload, pagination and polling excluded).",
        "detail_view": "Opening one Todo detail (auto-refresh and polling excluded).",
        "search": "One explicit search or filter submission whose list load succeeded.",
        "create": "One successfully created manual Todo.",
        "dima_import": "One manual Dima import batch with at least one successful item.",
    }

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema: Any, handler: Any) -> Any:
        """Publish per-member meanings beside the OpenAPI enum values."""

        schema = handler(core_schema)
        values = list(schema.get("enum", []))
        schema["x-enum-descriptions"] = [
            cls.__descriptions__.get(value, "") for value in values
        ]
        names = {member.value: member.name for member in cls}
        schema["x-enum-varnames"] = [names.get(value, str(value)) for value in values]
        schema["x-enumNames"] = list(schema["x-enum-varnames"])
        return schema


# Every metric is keyed by an explicit action, which is also the value stored on
# the event row. Keeping this tuple in one place prevents callers from silently
# omitting an in-scope behaviour from dashboards/tests.
ALL_USAGE_ACTIONS: tuple[TodoUsageAction, ...] = (
    TodoUsageAction.LIST_VIEW,
    TodoUsageAction.DETAIL_VIEW,
    TodoUsageAction.SEARCH,
    TodoUsageAction.CREATE,
    TodoUsageAction.DIMA_IMPORT,
)


class TodoUsageDimension(StrEnum):
    """Dimensions supported by the aggregate query surface."""

    DATE = "date"
    ACTION = "action"
    SPACE = "space"
    TODO = "todo"


DEFAULT_USAGE_DIMENSIONS: tuple[TodoUsageDimension, ...] = (
    TodoUsageDimension.DATE,
    TodoUsageDimension.ACTION,
)

# One canonical order shared by SQL column construction, row decoding and the
# HTTP response. Callers may submit dimensions in any order; normalizing here
# keeps every layer aligned instead of relying on incidental argument order.
USAGE_DIMENSION_ORDER: tuple[TodoUsageDimension, ...] = (
    TodoUsageDimension.DATE,
    TodoUsageDimension.ACTION,
    TodoUsageDimension.SPACE,
    TodoUsageDimension.TODO,
)


def canonicalize_usage_dimensions(
    dimensions: tuple[TodoUsageDimension, ...] | list[TodoUsageDimension] | set[TodoUsageDimension],
) -> tuple[TodoUsageDimension, ...]:
    """Return the requested dimensions in the fixed date→action→space→todo order."""

    requested = set(dimensions)
    return tuple(
        dimension for dimension in USAGE_DIMENSION_ORDER if dimension in requested
    )


@dataclass(frozen=True)
class TodoUsageEventRecord:
    """One persisted user-initiated usage fact."""

    event_id: str
    action: TodoUsageAction
    space_id: int
    user_id: str
    event_date: date
    todo_id: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class TodoUsageEventWrite:
    """Write payload; ``client_event_id`` makes retries idempotent."""

    event_id: str
    action: TodoUsageAction
    space_id: int
    user_id: str
    event_date: date
    todo_id: str | None = None
    client_event_id: str | None = None


@dataclass(frozen=True)
class TodoUsageStat:
    """One aggregated PV/UV bucket; ungrouped dimensions stay ``None``."""

    pv: int
    uv: int
    event_date: date | None = None
    action: TodoUsageAction | None = None
    space_id: int | None = None
    todo_id: str | None = None


@dataclass(frozen=True)
class TodoUsageQuery:
    """Filtered aggregate query across the selected dimensions."""

    date_from: date
    date_to: date
    dimensions: tuple[TodoUsageDimension, ...] = DEFAULT_USAGE_DIMENSIONS
    action: TodoUsageAction | None = None
    space_id: int | None = None
    todo_id: str | None = None


@dataclass(frozen=True)
class TodoUsageQueryResult:
    """Module totals plus the requested dimensional buckets."""

    buckets: tuple[TodoUsageStat, ...]
    total_pv: int
    total_uv: int


__all__ = [
    "ALL_USAGE_ACTIONS",
    "BUSINESS_TIMEZONE",
    "DEFAULT_USAGE_DIMENSIONS",
    "MAX_USAGE_CLIENT_EVENT_ID_LENGTH",
    "MAX_USAGE_EVENT_ID_LENGTH",
    "MAX_USAGE_QUERY_SPAN_DAYS",
    "MAX_USAGE_TODO_ID_LENGTH",
    "MAX_USAGE_USER_ID_LENGTH",
    "USAGE_DIMENSION_ORDER",
    "TodoUsageAction",
    "TodoUsageDimension",
    "TodoUsageEventRecord",
    "TodoUsageEventWrite",
    "TodoUsageQuery",
    "TodoUsageQueryResult",
    "TodoUsageStat",
    "business_today",
    "canonicalize_usage_dimensions",
]
