"""Real SQL/DI dispatch and replanning through the retrying L1 HTTP boundary."""

import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from injector import Injector

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver import (
    openapi_bot_delivery,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
    OpenApiBotDeliveryPort,
    OpenApiBotError,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeSender,
    LiveBots,
)


@pytest.fixture
def runtime(business, replanning_configs, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(openapi_bot_delivery.asyncio, "sleep", sleep)
    state = SimpleNamespace(
        sends=[],
        polls=[],
        runs={},
        attempts=Counter(),
        fail_sends=False,
        fail_polls=False,
        sleep=sleep,
    )
    decision = {
        "schema_version": "todo-replan@1",
        "action": "DO_NOTHING",
        "reason": "继续等待当前任务完成，不修改执行计划。",
        "adjustment": "",
        "stages": [
            {"stage": name, "action": "DO_NOTHING", "adjustment": ""}
            for name in ("z_design", "a_build")
        ],
    }

    def handler(request):
        if request.method == "GET":
            state.polls.append(request.url.path)
            if state.fail_polls:
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"status": "COMPLETED", "result": {"content": decision}},
                },
            )
        assert request.url.path == "/openapi/v1/messages"
        body = json.loads(request.content)
        state.sends.append(body)
        key = body["message_id"]
        state.attempts[key] += 1
        # Provider-side deduplication models acceptance before the response is lost.
        state.runs.setdefault(
            key,
            {
                "message_id": key,
                "session_id": body["metadata"].get("session_id", f"session-{key}"),
            },
        )
        if state.fail_sends or state.attempts[key] < 4:
            raise httpx.ReadTimeout("response lost after acceptance", request=request)
        return httpx.Response(200, json={"code": 0, "data": state.runs[key]})

    bot = L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for interface, value in (
        (DatabasePlugin, business.db),
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, bot),
        (NotifyMessagesProvider, FakeSender()),
    ):
        injector.binder.bind(interface, to=value)
    state.service = injector.get(ProductProfileServiceProtocol)
    state.repository = injector.get(RolloutRepository)
    return state


@pytest.mark.asyncio
async def test_stage_and_both_planner_messages_retry_without_duplicate_runs(
    business, runtime
):
    service = runtime.service
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("retrying", business.stages)
        collet = await service.create_product_collet(profile.id, "original task")
        history = await service.query_collet_rollout(collet.id)
        rollout_id = history.current_rollout_id
        first = await service.interactive(rollout_id, "feedback-1", "进度怎么样？")
        second = await service.interactive(
            rollout_id, "feedback-2", "  保留原文\n谢谢 "
        )
        history = await service.query_collet_rollout(collet.id)

    assert collet.status.value == "RUNNING"
    assert first.type.value == second.type.value == "DO_NOTHING"
    assert len(history) == 1
    assert len(runtime.sends) == 12
    assert len(runtime.runs) == 3  # One worker run, one bootstrap and one follow-up.
    assert len(runtime.polls) == 2
    assert runtime.sleep.await_count == 9
    assert set(runtime.attempts.values()) == {4}
    worker, bootstrap, followup = (runtime.sends[index] for index in (0, 4, 8))
    for offset in (0, 4, 8):
        assert all(
            body == runtime.sends[offset] for body in runtime.sends[offset : offset + 4]
        )
    assert worker["bot_id"] == "worker:creator"
    assert (
        history[0].stages[0].session_id
        == runtime.runs[worker["message_id"]]["session_id"]
    )
    assert bootstrap["bot_id"] == followup["bot_id"] == "todo-planner:planner-owner"
    assert "session_id" not in bootstrap["metadata"]
    assert bootstrap["message"] == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={collet.id}，任务描述=original task\n"
        "用户互动信息: 进度怎么样？"
    )
    assert (
        followup["metadata"]["session_id"]
        == runtime.runs[bootstrap["message_id"]]["session_id"]
    )
    assert followup["message"] == "  保留原文\n谢谢 "
    # Existing receipt replay remains side-effect free after successful retries.
    with actor_context_scope(business.owner):
        assert (
            await service.interactive(rollout_id, "feedback-2", "  保留原文\n谢谢 ")
            == second
        )
    assert len(runtime.sends) == 12
    assert len(runtime.polls) == 2


@pytest.mark.asyncio
async def test_replan_poll_failure_is_not_retried_after_successful_send(
    business, runtime
):
    with actor_context_scope(business.owner):
        profile = await runtime.service.create_product_profile(
            "polling", business.stages
        )
        collet = await runtime.service.create_product_collet(
            profile.id, "original task"
        )
        history = await runtime.service.query_collet_rollout(collet.id)
        runtime.fail_polls = True
        with pytest.raises(OpenApiBotError, match="server error: 503"):
            await runtime.service.interactive(
                history.current_rollout_id, "feedback", "进度？"
            )
    assert len(runtime.sends) == 8  # Four attempts for each send, not a planner resend.
    assert len(runtime.runs) == 2
    assert len(runtime.polls) == 1
    assert runtime.sleep.await_count == 6


@pytest.mark.asyncio
async def test_send_exhaustion_propagates_and_leaves_unknown_stage_unbound(
    business, runtime
):
    runtime.fail_sends = True
    with actor_context_scope(business.owner):
        profile = await runtime.service.create_product_profile(
            "exhausted", business.stages
        )
        with pytest.raises(OpenApiBotError):
            await runtime.service.create_product_collet(profile.id, "original task")
    assert len(runtime.sends) == 4
    assert len(runtime.runs) == 1
    assert runtime.sleep.await_count == 3
    stage_id = int(runtime.sends[0]["metadata"]["product_stage_attempt"].split(":")[-1])
    with actor_context_scope(business.owner):
        snapshot = runtime.repository.locate(stage_id, "stage")
    record = next(record for record in snapshot.records if record.stage_id == stage_id)
    assert record.dispatch_state == "unknown"
    assert record.route is None
    assert snapshot.current().stages[0].status.value == "CREATE"
    assert snapshot.current().stages[0].session_id == ""


@pytest.mark.asyncio
async def test_planner_send_exhaustion_propagates_without_polling_or_plan_changes(
    business, runtime
):
    with actor_context_scope(business.owner):
        profile = await runtime.service.create_product_profile(
            "planner-exhausted", business.stages
        )
        collet = await runtime.service.create_product_collet(
            profile.id, "original task"
        )
        before = await runtime.service.query_collet_rollout(collet.id)
        runtime.fail_sends = True
        with pytest.raises(OpenApiBotError):
            await runtime.service.interactive(
                before.current_rollout_id, "feedback", "进度？"
            )
        after = await runtime.service.query_collet_rollout(collet.id)
    assert len(runtime.sends) == 8
    assert len(runtime.runs) == 2
    assert runtime.polls == []
    assert runtime.sleep.await_count == 6
    assert after.current_rollout_id == before.current_rollout_id
    assert len(after) == 1
    assert runtime.sends[-1]["bot_id"] == "todo-planner:planner-owner"
    assert all(body == runtime.sends[4] for body in runtime.sends[4:])
