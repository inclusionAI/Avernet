"""Backend-to-Bot dispatch contract for scheduled Dima scanning."""

from __future__ import annotations

import json
from abc import abstractmethod
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import NAMESPACE_URL, uuid5

from agentclaw.community.core.task.domain.identity import compose_bot_identity
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportRuleRecord,
)

_AUTO_IMPORT_ACTION = "todo.auto_import.scan"
_AUTO_IMPORT_API_BASE = (
    "/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules"
)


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

    def __init__(self, bot: OpenApiBotPort, *, backend_base_url: str) -> None:
        self._bot = bot
        normalized_backend_url = backend_base_url.strip()
        if not normalized_backend_url:
            raise ValueError("automatic Dima import backend URL is not configured")
        self._backend_base_url = normalized_backend_url.rstrip("/")

    async def dispatch(self, rule: TodoAutoImportRuleRecord, *, now: datetime) -> str:
        if (
            not isinstance(rule.scheduler_bot_id, str)
            or not rule.scheduler_bot_id.strip()
        ):
            raise ValueError("automatic Dima import rule has no scheduler Bot")
        context = {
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
        rule_path = f"{_AUTO_IMPORT_API_BASE}/{rule.rule_id}"
        process_path = f"{rule_path}/items/process"
        backend_url = self._backend_base_url
        message = "\n".join(
            [
                "[DIMA-TODO-IMPORT] 执行一次 Dima 自动导入任务，完成后退出本次对话。",
                "触发来源: Avernet 后端定时调度",
                f"触发时间: {now.isoformat()}",
                f"读取范围: {', '.join(rule.source_container_ids)}",
                f"筛选条件: {rule.filter_text}",
                f"目标空间: {rule.space_id}",
                f"待办 Bot 小队: {rule.bot_id}",
                f"创建者: {rule.created_by}",
                "任务要求:",
                "1. 只读取上面列出的 Dima 空间/项目，不要访问未列出的容器。",
                "2. 按筛选条件选择需要导入的工作项，并记录 source_updated_at。",
                "3. 为每个命中项调用 process API，一次完成创建 Todo 和写入 checkpoint："
                f"{backend_url}{process_path}。",
                "4. 请求体使用 title、description、source；如果所有容器都已完成扫描，才在最后一个 item 请求中携带 cursor_updated_at。",
                "5. 该接口会在重复导入时返回 duplicate + existing todo_id，可在请求失败后原样重试；不要伪造成 imported。",
                "6. 如果某个 Dima 容器无权限或读取失败，本轮不要更新 cursor_updated_at，如实际有可处理的 item则返回 failed 或如实报错。",
                "运行上下文:",
                json.dumps(context, ensure_ascii=False, indent=2, sort_keys=True),
                "回写接口:",
                f"- 处理并写入检查点: {backend_url}{process_path}",
            ]
        )
        result = await self._bot.send_message(
            bot_id=compose_bot_identity(rule.scheduler_bot_id, rule.created_by),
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
