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
    TodoAutoImportScheduleType,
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
        "name": "自动导入",
        "space_id": 7,
        "source_container_ids": ("W1", "P1"),
        "filter_text": "高优研发事项",
        "bot_id": "team_1",
        "scheduler_bot_id": "scheduler_bot",
        "trigger_interval_seconds": 1800,
        "schedule_type": TodoAutoImportScheduleType.INTERVAL,
        "cron_expression": "*/30 * * * *",
        "timeout_secs": 1800,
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


class _BotRepository:
    def __init__(self, bot: dict[str, Any] | None = None) -> None:
        self.bot = bot or {"active_engine": "openclaw"}
        self.calls: list[tuple[str, str]] = []

    def get_by_id_and_owner(
        self,
        bot_id: str,
        owner_id: str,
        *,
        execution_options: dict | None = None,
        env: str | None = None,
    ) -> dict[str, Any] | None:
        assert execution_options is None
        assert env is None
        self.calls.append((bot_id, owner_id))
        return self.bot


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


def test_dispatch_loads_skill_and_sends_only_dynamic_scan_context() -> None:
    bot = _Bot()
    bot_repository = _BotRepository()
    service = TodoAutoImportBotDispatchService(
        bot,
        bot_repository,
        backend_base_url="https://backend.example",
    )

    import asyncio

    result = asyncio.run(service.dispatch(_rule(), now=NOW))

    assert result == "run_1"
    assert bot_repository.calls == [("scheduler_bot", "user_1")]
    assert len(bot.calls) == 1
    assert bot.calls[0]["bot_id"] == "scheduler_bot:user_1"
    assert bot.calls[0]["message_id"] is not None
    message = bot.calls[0]["message"]
    payload = bot.calls[0]["metadata"]["todo_auto_import_dispatch"]
    assert payload == {
        "action": "todo.auto_import.scan",
        "rule_id": "rule_1",
        "rule_name": "自动导入",
        "timeout_secs": 1800,
        "space_id": 7,
        "source_type": "dima",
        "source_container_ids": ["W1", "P1"],
        "starting_cursor_updated_at": None,
        "scan_complete_cursor_updated_at": NOW.isoformat(),
        "triggered_at": NOW.isoformat(),
    }
    assert "[TODO-AUTO-IMPORT]" in message
    assert (
        "/home/admin/.openclaw/workspace/skills/skills-repo/infra/avernet/"
        "bbs-todo-auto-import/SKILL.md"
    ) in message
    assert "后端地址：https://backend.example" in message
    assert "规则 ID：rule_1" in message
    assert "来源系统：Dima" in message
    assert "扫描范围：W1、P1" in message
    assert "筛选条件：高优研发事项" in message
    assert "增量起点：无" in message
    assert f"本轮截止水位：{NOW.isoformat()}" in message
    assert "/items/process" not in message
    assert "/scan-complete" not in message
    assert "created_by" not in message
    assert "team_1" not in message
    assert "任务要求" not in message
    assert "运行上下文" not in message


def test_dispatch_fails_closed_for_unsupported_runtime_engine() -> None:
    service = TodoAutoImportBotDispatchService(
        _Bot(),
        _BotRepository({"active_engine": "teclaw"}),
        backend_base_url="https://backend.example",
    )

    import asyncio

    with pytest.raises(
        ValueError,
        match="not implemented for runtime engine: 'teclaw'",
    ):
        asyncio.run(service.dispatch(_rule(), now=NOW))


def test_dispatch_backend_url_is_required() -> None:
    with pytest.raises(ValueError, match="backend URL is not configured"):
        TodoAutoImportBotDispatchService(_Bot(), _BotRepository(), backend_base_url=" ")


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
