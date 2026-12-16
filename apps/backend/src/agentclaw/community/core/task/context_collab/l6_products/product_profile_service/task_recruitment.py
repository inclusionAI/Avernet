"""Trusted, request-scoped admission for manual task HandOff creation only."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json

from agentclaw.community.core.errors import Forbidden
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


@dataclass(frozen=True)
class TaskAdmission:
    initiator: str
    caller: str
    selector: dict[str, str] | None


@dataclass(frozen=True)
class TaskRecruitmentPolicy:
    """Boot-supplied exact grants: (tenant, env, app_id, agent_code, bot_uuid)."""

    enabled: bool = False
    grants: frozenset[tuple[str, str, int, str, str]] = frozenset()

    @classmethod
    def from_deployment(cls, raw: str | None) -> "TaskRecruitmentPolicy":
        """An absent or malformed opt-in never authorizes a caller."""
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
            if (
                type(data) is not dict
                or set(data) != {"enabled", "grants"}
                or data["enabled"] is not True
                or type(data["grants"]) is not list
                or not data["grants"]
                or any(type(row) is not list or len(row) != 5 for row in data["grants"])
            ):
                return cls()
            return cls(True, frozenset(tuple(row) for row in data["grants"]))
        except (ValueError, TypeError, RecursionError):
            return cls()

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.grants) is not frozenset:
            raise ValueError("invalid task recruitment policy")
        for grant in self.grants:
            if type(grant) is not tuple or len(grant) != 5:
                raise ValueError("invalid task recruitment grant")
            tenant, env, app_id, agent, bot = grant
            if type(app_id) is not int or any(
                type(field) is not str or not field.strip() or field.strip() != field
                for field in (tenant, env, agent, bot)
            ):
                raise ValueError("invalid task recruitment identity")

    def admit(
        self,
        *,
        tenant: str,
        env: str,
        app_id: int,
        agent_code: str,
        bot_uuid: str,
        initiator: str,
        selector: dict[str, str] | None,
    ) -> TaskAdmission:
        grant = (tenant, env, app_id, agent_code, bot_uuid)
        if not self.enabled or bot_uuid != initiator or grant not in self.grants:
            raise Forbidden("task recruitment is not authorized")
        return TaskAdmission(
            initiator, json.dumps(grant, separators=(",", ":")), selector
        )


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
