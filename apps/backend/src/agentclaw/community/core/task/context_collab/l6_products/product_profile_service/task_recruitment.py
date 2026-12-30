"""Trusted, request-scoped admission for manual scoped HandOff creation only."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)


def validate_selector(selector: object) -> dict[str, str]:
    if type(selector) is not dict or set(selector) not in ({"bot_id"}, {"bot_name"}):
        raise Invalid("target_bot requires exactly one name or ID")
    key, value = next(iter(selector.items()))
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or not value.isprintable()
        or len(value) > 256
    ):
        raise Invalid("invalid target_bot selector")
    if key == "bot_id":
        bot, sep, entity = value.partition(":")
        if not sep or not bot.strip() or not entity.strip():
            raise Invalid("target_bot requires a complete Bot ID")
    return {key: value}


def validate_search_query(value: object) -> str:
    if type(value) is not str or not value.strip() or len(value) > 2048:
        raise Invalid("invalid search_query")
    return value.strip()


@dataclass(frozen=True)
class TaskAdmission:
    initiator: str
    caller: str
    selector: dict[str, str] | None
    hook: str
    search_query: str | None = None


_CURRENT: ContextVar[TaskAdmission | None] = ContextVar("task_admission", default=None)


def active_task_admission() -> TaskAdmission | None:
    return _CURRENT.get()


@contextmanager
def task_admission_scope(admission: TaskAdmission) -> Iterator[None]:
    token = _CURRENT.set(admission)
    try:
        yield
    finally:
        _CURRENT.reset(token)
