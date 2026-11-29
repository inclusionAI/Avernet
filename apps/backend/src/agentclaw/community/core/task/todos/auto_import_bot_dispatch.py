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
            "starting_cursor_updated_at": (
                rule.cursor_updated_at.isoformat()
                if rule.cursor_updated_at is not None
                else None
            ),
            "scan_complete_cursor_updated_at": now.isoformat(),
            "filter_text": rule.filter_text,
            "scheduler_bot_id": rule.scheduler_bot_id,
            "bot_team_id": rule.bot_id,
            "created_by": rule.created_by,
            "triggered_at": now.isoformat(),
        }
        rule_path = f"{_AUTO_IMPORT_API_BASE}/{rule.rule_id}"
        process_path = f"{rule_path}/items/process"
        scan_complete_path = f"{rule_path}/scan-complete"
        backend_url = self._backend_base_url
        message = "\n".join(
            [
                "[DIMA-TODO-IMPORT] 执行一次 Dima 自动导入任务，完成后退出本次对话。",
                "触发来源: Avernet 后端定时调度",
                f"触发时间: {now.isoformat()}",
                "读取范围（Dima 容器 ID，以 ID 为准）:",
                *[
                    f"- {container_id}"
                    for container_id in rule.source_container_ids
                ],
                f"筛选条件: {rule.filter_text}",
                (
                    "增量查询起点: "
                    f"source_updated_at >= {rule.cursor_updated_at.isoformat()}"
                    if rule.cursor_updated_at is not None
                    else "增量查询起点: 从 Dima 当前可见数据开始"
                ),
                f"本轮扫描截止水位: {now.isoformat()}",
                "任务要求:",
                "1. 只读取上面列出的 Dima 容器，不要访问未列出的容器；按筛选条件选择工作项。",
                "2. 只处理满足增量查询条件且属于本轮扫描截止水位内的 Dima 工作项；记录每项的 source_updated_at。",
                "3. 每命中一个工作项调用一次处理接口，请求体仅使用 title、description、source：",
                f"{backend_url}{process_path}",
                "4. 处理接口对同一个 Dima item 是幂等的；重复导入会返回 duplicate "
                "和已有 todo_id，不要伪造成 imported。",
                "5. 所有容器都成功读取，且所有命中项都完成处理后，调用扫描完成接口，请求体仅使用 cursor_updated_at：",
                f"{backend_url}{scan_complete_path}",
                f"cursor_updated_at 必须使用本轮扫描截止水位 {now.isoformat()}。",
                "6. 如果容器读取失败、无权限、存在处理失败的 item，或扫描没有完整完成，不要调用扫描完成接口，直接如实退出本次任务。",
                "以下背景信息仅用于理解，处理接口会根据 rule_id 自动绑定，不需要也不允许上报：",
                f"- 导入目标空间 ID: {rule.space_id}",
                f"- 导入结果绑定的 Bot 小队 ID: {rule.bot_id}",
                f"- 规则创建者: {rule.created_by}",
                "运行上下文:",
                json.dumps(context, ensure_ascii=False, indent=2, sort_keys=True),
                "接口:",
                f"- 处理一个 Dima item: {backend_url}{process_path}",
                f"- 完成一轮完整扫描: {backend_url}{scan_complete_path}",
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
