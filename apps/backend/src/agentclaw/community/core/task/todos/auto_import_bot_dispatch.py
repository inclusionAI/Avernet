"""Backend-to-Bot dispatch contract for scheduled Dima scanning."""

from __future__ import annotations

import json
from abc import abstractmethod
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import NAMESPACE_URL, uuid5

from agentclaw.community.core.task.domain.identity import compose_bot_identity
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportRuleRecord,
)

_AUTO_IMPORT_ACTION = "todo.auto_import.scan"


@runtime_checkable
class TodoAutoImportBotDispatchProtocol(Protocol):
    @abstractmethod
    async def dispatch(self, rule: TodoAutoImportRuleRecord, *, now: datetime) -> str:
        """Send one scan instruction to the rule's scheduler Bot."""
        ...


class UnavailableTodoAutoImportBotDispatch(TodoAutoImportBotDispatchProtocol):
    """Fail-closed dispatch used when no Bot transport is configured."""

    def __init__(self, reason: str = "OpenApiBotPort is not configured") -> None:
        self._reason = reason

    async def dispatch(self, rule: TodoAutoImportRuleRecord, *, now: datetime) -> str:
        raise ValueError(f"scheduler Bot dispatch unavailable: {self._reason}")


class TodoAutoImportBotDispatchService(TodoAutoImportBotDispatchProtocol):
    """Deliver scheduling work to the Bot that owns Dima query capability."""

    def __init__(self, bot: OpenApiBotPort) -> None:
        self._bot = bot

    async def dispatch(self, rule: TodoAutoImportRuleRecord, *, now: datetime) -> str:
        if not isinstance(rule.scheduler_bot_id, str) or not rule.scheduler_bot_id.strip():
            raise ValueError("automatic Dima import rule has no scheduler Bot")
        payload = {
            "action": _AUTO_IMPORT_ACTION,
            "rule_id": rule.rule_id,
            "space_id": rule.space_id,
            "source_type": "dima",
            "source_container_ids": list(rule.source_container_ids),
            "filter_text": rule.filter_text,
            "scheduler_bot_id": rule.scheduler_bot_id,
            "bot_team_id": rule.bot_id,
            "created_by": rule.created_by,
            "triggered_at": now.isoformat(),
        }
        result = await self._bot.send_message(
            bot_id=compose_bot_identity(rule.scheduler_bot_id, rule.created_by),
            message=json.dumps(payload, ensure_ascii=False, sort_keys=True),
            metadata={"todo_auto_import_dispatch": payload},
            message_id=str(
                uuid5(
                    NAMESPACE_URL,
                    f"avernet-todo-auto-import:{rule.rule_id}:{now.isoformat()}",
                )
            ),
        )
        if not str(result.run_id or "").strip():
            raise ValueError("scheduler Bot dispatch returned no run id")
        return str(result.run_id)


__all__ = [
    "TodoAutoImportBotDispatchProtocol",
    "TodoAutoImportBotDispatchService",
    "UnavailableTodoAutoImportBotDispatch",
]

