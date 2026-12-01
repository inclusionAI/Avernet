from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from agentclaw.community.core.task.task_runner.client.ports import BotSendResult
from agentclaw.community.core.task.todos.auto_import_bot_dispatch import (
    TodoAutoImportBotDispatchService,
    UnavailableTodoAutoImportBotDispatch,
)
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportRuleRecord,
    TodoAutoImportRuleStatus,
    TodoAutoImportTriggerStatus,
)
from agentclaw.community.core.task.todos.auto_import_scheduler import (
    TodoAutoImportScheduler,
)
from agentclaw.community.di.todo_config import TodoAutoImportSchedulerConfig

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def _rule(**overrides: Any) -> TodoAutoImportRuleRecord:
    values: dict[str, Any] = {
        "rule_id": "rule_1",
        "space_id": 7,
        "source_container_ids": ("W1", "P1"),
        "filter_text": "高优研发事项",
        "bot_id": "team_1",
        "scheduler_bot_id": "scheduler_bot",
        "trigger_interval_seconds": 1800,
        "cron_expression": "*/30 * * * *",
        "status": TodoAutoImportRuleStatus.ENABLED,
        "cursor_updated_at": None,
        "created_by": "user_1",
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return TodoAutoImportRuleRecord(**values)


class _Bot:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send_message(
        self,
        *,
        bot_id: str,
        message: str,
        metadata: dict[str, Any],
        message_id: str | None = None,
    ) -> BotSendResult:
        self.calls.append(
            {
                "bot_id": bot_id,
                "message": message,
                "metadata": metadata,
                "message_id": message_id,
            }
        )
        return BotSendResult(run_id="run_1", session_id="session_1")


class _Dispatch:
    def __init__(self) -> None:
        self.calls: list[tuple[TodoAutoImportRuleRecord, datetime]] = []

    async def dispatch(self, rule: TodoAutoImportRuleRecord, *, now: datetime) -> str:
        self.calls.append((rule, now))
        if rule.rule_id == "failed_rule":
            raise ValueError("delivery failed")
        return "run_1"


class _Repository:
    def __init__(self, rules: tuple[TodoAutoImportRuleRecord, ...]) -> None:
        self.rules = rules
        self.results: list[tuple[str, datetime, TodoAutoImportTriggerStatus]] = []

    def list_due_rules(
        self, *, now: datetime, limit: int
    ) -> tuple[TodoAutoImportRuleRecord, ...]:
        assert now.tzinfo is not None
        assert limit == 10
        return self.rules

    def mark_trigger_result(
        self,
        *,
        rule_id: str,
        triggered_at: datetime,
        status: TodoAutoImportTriggerStatus,
    ) -> TodoAutoImportRuleRecord:
        self.results.append((rule_id, triggered_at, status))
        return _rule(rule_id=rule_id)


class _Cache:
    def __init__(self, token: str | None = "lease") -> None:
        self.token = token

    def acquire_lock_strict(self, key: str, ttl: int) -> str | None:
        assert key == "todo:auto-import:scheduler"
        assert ttl == 120
        return self.token

    def release_lock(self, key: str, token: str) -> bool:
        assert key == "todo:auto-import:scheduler"
        assert token == "lease"
        return True


def _config() -> TodoAutoImportSchedulerConfig:
    return TodoAutoImportSchedulerConfig(
        enabled=True,
        interval=1,
        interval_jitter=0,
        batch_size=10,
        lock_ttl=120,
    )


def test_dispatch_sends_structured_scan_job_to_owner_scoped_bot() -> None:
    bot = _Bot()
    service = TodoAutoImportBotDispatchService(
        bot,
        backend_base_url="https://backend.example",
    )

    import asyncio

    result = asyncio.run(service.dispatch(_rule(), now=NOW))

    assert result == "run_1"
    assert len(bot.calls) == 1
    assert bot.calls[0]["bot_id"] == "scheduler_bot:user_1"
    assert bot.calls[0]["message_id"] is not None
    message = bot.calls[0]["message"]
    payload = bot.calls[0]["metadata"]["todo_auto_import_dispatch"]
    assert payload["action"] == "todo.auto_import.scan"
    assert payload["rule_id"] == "rule_1"
    assert payload["space_id"] == 7
    assert payload["source_container_ids"] == ["W1", "P1"]
    assert payload["starting_cursor_updated_at"] is None
    assert payload["scan_complete_cursor_updated_at"] == NOW.isoformat()
    assert payload["scheduler_bot_id"] == "scheduler_bot"
    assert "[DIMA-TODO-IMPORT]" in message
    assert "读取范围（Dima 容器 ID，以 ID 为准）:" in message
    assert "- W1" in message
    assert "- P1" in message
    assert "筛选条件: 高优研发事项" in message
    assert "增量查询起点: 从 Dima 当前可见数据开始" in message
    assert f"本轮扫描截止水位: {NOW.isoformat()}" in message
    assert (
        "https://backend.example/api/v1/collaboration/tasks/todos/"
        "sources/dima/auto-import-rules/rule_1/items/process"
    ) in message
    assert (
        "https://backend.example/api/v1/collaboration/tasks/todos/"
        "sources/dima/auto-import-rules/rule_1/scan-complete"
    ) in message
    assert "不要调用扫描完成接口" in message
    assert "处理接口会根据 rule_id 自动绑定" in message


def test_dispatch_backend_url_is_required() -> None:
    with pytest.raises(ValueError, match="backend URL is not configured"):
        TodoAutoImportBotDispatchService(_Bot(), backend_base_url=" ")


def test_unavailable_dispatch_fails_closed() -> None:
    import asyncio

    service = UnavailableTodoAutoImportBotDispatch("missing transport")

    with pytest.raises(ValueError, match="scheduler Bot dispatch unavailable"):
        asyncio.run(service.dispatch(_rule(), now=NOW))


def test_scheduler_only_dispatches_and_records_results() -> None:
    rules = (_rule(), _rule(rule_id="failed_rule"))
    repository = _Repository(rules)
    scheduler = TodoAutoImportScheduler(
        repository=repository,
        dispatch=_Dispatch(),
        cache=_Cache(),
        config=_config(),
    )

    import asyncio

    result = asyncio.run(scheduler.run_once())

    assert result == {
        "status": "executed",
        "due": 2,
        "dispatched": 1,
        "failed": 1,
    }
    assert [item[2] for item in repository.results] == [
        TodoAutoImportTriggerStatus.DISPATCHED,
        TodoAutoImportTriggerStatus.FAILED,
    ]
    assert repository.results[0][1] == repository.results[1][1]
    assert repository.results[0][1].tzinfo is not None


def test_scheduler_leaves_lock_holder_to_another_process() -> None:
    repository = _Repository((_rule(),))
    scheduler = TodoAutoImportScheduler(
        repository=repository,
        dispatch=_Dispatch(),
        cache=_Cache(token=None),
        config=_config(),
    )

    import asyncio

    assert asyncio.run(scheduler.run_once()) == {
        "status": "lock_held",
        "dispatched": 0,
        "failed": 0,
    }
    assert repository.results == []
