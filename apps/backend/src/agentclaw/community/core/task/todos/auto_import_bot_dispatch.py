"""Backend-to-Bot dispatch contract for scheduled Dima scanning."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import NAMESPACE_URL, uuid5

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.domain.identity import compose_bot_identity
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportRuleRecord,
)
from agentclaw.community.core.task.todos.auto_import_prompt import (
    bbs_todo_auto_import_skill_md_path,
    format_todo_auto_import_instruction,
)
from agentclaw.community.core.workspace.skill_layout import (
    runtime_layout_engine_for_bot,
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

    def __init__(
        self,
        bot: OpenApiBotPort,
        bot_repository: BotRepository,
        *,
        backend_base_url: str,
    ) -> None:
        self._bot = bot
        self._bot_repository = bot_repository
        normalized_backend_url = backend_base_url.strip()
        if not normalized_backend_url:
            raise ValueError("automatic Dima import backend URL is not configured")
        self._backend_base_url = normalized_backend_url.rstrip("/")

    async def dispatch(self, rule: TodoAutoImportRuleRecord, *, now: datetime) -> str:
        scheduler_bot_id = rule.scheduler_bot_id
        if not isinstance(scheduler_bot_id, str) or not scheduler_bot_id.strip():
            raise ValueError("automatic Dima import rule has no scheduler Bot")
        scheduler_bot_id = scheduler_bot_id.strip()
        scheduler_bot = self._bot_repository.get_by_id_and_owner(
            scheduler_bot_id,
            rule.created_by,
        )
        if scheduler_bot is None:
            raise ValueError("automatic Dima import scheduler Bot is unavailable")
        skill_md_path = bbs_todo_auto_import_skill_md_path(
            runtime_layout_engine_for_bot(scheduler_bot)
        )
        context = {
            "action": _AUTO_IMPORT_ACTION,
            "rule_id": rule.rule_id,
            "rule_name": rule.name,
            "space_id": rule.space_id,
            "source_type": "dima",
            "source_container_ids": list(rule.source_container_ids),
            "starting_cursor_updated_at": (
                rule.cursor_updated_at.isoformat()
                if rule.cursor_updated_at is not None
                else None
            ),
            "scan_complete_cursor_updated_at": now.isoformat(),
            "triggered_at": now.isoformat(),
            "timeout_secs": rule.timeout_secs,
        }
        message = format_todo_auto_import_instruction(
            backend_url=self._backend_base_url,
            rule_id=rule.rule_id,
            rule_name=rule.name,
            source_container_ids=rule.source_container_ids,
            filter_text=rule.filter_text,
            timeout_secs=rule.timeout_secs,
            starting_cursor=rule.cursor_updated_at,
            scan_cutoff=now,
            skill_md_path=skill_md_path,
        )
        result = await self._bot.send_message(
            bot_id=compose_bot_identity(scheduler_bot_id, rule.created_by),
            message=message,
            metadata={"todo_auto_import_dispatch": context},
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
