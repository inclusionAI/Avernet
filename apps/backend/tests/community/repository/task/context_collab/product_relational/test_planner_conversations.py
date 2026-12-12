"""Real SQL/DI planning-session reuse, independent of worker and rollout identity."""

import asyncio
from dataclasses import replace

import pytest
from injector import Injector

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
    ContextCollabNotFoundError as Missing,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ExecutionIdentity,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    EventRow,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.replanning_conversations import (
    SqlReplanningConversations,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeBot,
    LiveBots,
    FakeSender,
)


def assemble(business, configs, bot):
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for interface, value in (
        (DatabasePlugin, business.db),
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, configs),
        (OpenApiBotDeliveryPort, bot),
        (NotifyMessagesProvider, FakeSender()),
    ):
        injector.binder.bind(interface, to=value)
    return injector.get(ProductProfileServiceProtocol)


async def create(service, business):
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("conversation", business.stages)
        collet = await service.create_product_collet(profile.id, "original Collet task")
        history = await service.query_collet_rollout(collet.id)
    return collet.id, history.current_rollout_id


def noop(bot):
    payload = {
        "schema_version": "todo-replan@1",
        "action": "DO_NOTHING",
        "reason": "当前实现仍在执行，等待验收后才能确认结果；这次只回答进度，不修改方案。",
        "adjustment": "",
        "stages": [
            {"stage": name, "action": "DO_NOTHING", "adjustment": ""}
            for name in ("z_design", "a_build")
        ],
    }
    bot.get_run.return_value = {"status": "COMPLETED", "result": {"content": payload}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "followup",
    ["谢谢，继续等结果", '  请保留换行\n和 "引号" \t', '{"feedback": "用户原文"}'],
)
async def test_same_collet_reuses_real_planner_session_across_callers_and_restart(
    business, replanning_configs, followup
):
    bot = FakeBot()
    noop(bot)
    service = assemble(business, replanning_configs, bot)
    collet_id, rollout_id = await create(service, business)
    with actor_context_scope(business.owner):
        first = await service.interactive(rollout_id, "question-1", "现在进展如何？")
    restarted = assemble(business, replanning_configs, bot)
    other = ActorContext(PrincipalRef("human", "another-user"), "test")
    with actor_context_scope(other):
        second = await restarted.interactive(rollout_id, "question-2", followup)
        await restarted.interactive(rollout_id, "question-3", "第三次，继续交流")
    requests = bot.planning_requests
    assert len(requests) == 3
    assert requests[0]["message"] == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={collet_id}，任务描述=original Collet task\n"
        "用户互动信息: 现在进展如何？"
    )
    assert "session_id" not in requests[0]["metadata"]
    initial_run = requests[0]["message_id"]
    assert requests[1]["metadata"]["session_id"] == f"session-{initial_run}"
    assert requests[1]["message_id"] is None
    assert requests[1]["message"] == followup
    assert requests[2]["metadata"]["session_id"] == f"session-{initial_run}"
    assert requests[2]["message_id"] is None
    assert requests[2]["message"] == "第三次，继续交流"
    assert first.type.value == second.type.value == "DO_NOTHING"
    assert "只回答进度" in second.message
    with actor_context_scope(business.owner):
        history = await restarted.query_collet_rollout(collet_id)
        assert len(history) == 1
        count = bot.send_message.await_count
        assert (
            await restarted.interactive(rollout_id, "question-1", "现在进展如何？")
            == first
        )
        assert bot.send_message.await_count == count
        another_collet, another_rollout = await create(restarted, business)
        await restarted.interactive(another_rollout, "other-collet", "进度？")
    assert another_collet != collet_id
    assert "session_id" not in bot.planning_requests[-1]["metadata"]
    assert bot.planning_requests[-1]["message_id"] != initial_run
    assert bot.planning_requests[-1]["message"] == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={another_collet}，任务描述=original Collet task\n"
        "用户互动信息: 进度？"
    )
    with business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter(EventRow.event_kind.like("product_runtime.replanning.%"))
            .count()
            == 4
        )


@pytest.mark.asyncio
async def test_successor_rollout_keeps_the_collet_planning_conversation(
    business, replanning_configs
):
    bot = FakeBot("z_design", ("z_design", "a_build"))
    service = assemble(business, replanning_configs, bot)
    collet_id, rollout_id = await create(service, business)
    with actor_context_scope(business.owner):
        await service.interactive(rollout_id, "optimize", "补充实现边界")
        history = await service.query_collet_rollout(collet_id)
        assert history.current_rollout_id != rollout_id
        assert len(history) == 2
        current = await service.query_collet_rollout(collet_id, all_rollout=False)
        assert len(current) == 1
        assert current[0] == history[-1]
        assert current.current_rollout_id == history.current_rollout_id
        assert current[0].rollout_id != rollout_id
        noop(bot)
        await service.interactive(
            history.current_rollout_id, "follow-up", "调整后进展如何？"
        )
    first, second = bot.planning_requests
    assert second["metadata"]["session_id"] == f"session-{first['message_id']}"
    assert second["metadata"]["product_rollout_id"] == history.current_rollout_id
    assert second["message_id"] is None
    assert second["message"] == "调整后进展如何？"
    assert history[-1].content not in second["message"]


@pytest.mark.asyncio
async def test_session_is_saved_before_poll_failure_and_retry_does_not_open_another(
    business, replanning_configs
):
    bot = FakeBot()
    noop(bot)
    service = assemble(business, replanning_configs, bot)
    _, rollout_id = await create(service, business)
    bot.get_run.side_effect = RuntimeError("poll unavailable")
    with (
        actor_context_scope(business.owner),
        pytest.raises(RuntimeError, match="poll unavailable"),
    ):
        await service.interactive(rollout_id, "poll-retry", "进度？")
    bot.get_run.side_effect = None
    restarted = assemble(business, replanning_configs, bot)
    with actor_context_scope(business.owner):
        await restarted.interactive(rollout_id, "poll-retry", "进度？")
    first, second = bot.planning_requests
    assert second["metadata"]["session_id"] == f"session-{first['message_id']}"
    assert second["message"] == "进度？"


@pytest.mark.asyncio
async def test_invalid_decision_keeps_bound_session_for_the_next_question(
    business, replanning_configs
):
    bot = FakeBot()
    service = assemble(business, replanning_configs, bot)
    _, rollout_id = await create(service, business)
    bot.get_run.return_value = {"status": "COMPLETED", "result": "not a decision"}
    with (
        actor_context_scope(business.owner),
        pytest.raises(Invalid, match="todo-replan@1"),
    ):
        await service.interactive(rollout_id, "invalid-decision", "当前进度？")
    noop(bot)
    restarted = assemble(business, replanning_configs, bot)
    with actor_context_scope(business.owner):
        result = await restarted.interactive(
            rollout_id, "next-question", "请解释当前进度"
        )
    first, second = bot.planning_requests
    assert second["metadata"]["session_id"] == f"session-{first['message_id']}"
    assert second["message"] == "请解释当前进度"
    assert result.type.value == "DO_NOTHING"


@pytest.mark.asyncio
async def test_unresolved_first_delivery_retries_same_key_and_rejects_different_feedback(
    business, replanning_configs
):
    bot = FakeBot()
    noop(bot)
    service = assemble(business, replanning_configs, bot)
    _, rollout_id = await create(service, business)
    send = bot.send_message.side_effect
    bot.send_message.side_effect = RuntimeError("delivery outcome unknown")
    with (
        actor_context_scope(business.owner),
        pytest.raises(RuntimeError, match="delivery outcome unknown"),
    ):
        await service.interactive(rollout_id, "first", "进度？")
    first_request = bot.send_message.await_args.kwargs
    reserved_key = first_request["message_id"]
    assert first_request["message"].startswith(
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
    )
    with (
        actor_context_scope(business.owner),
        pytest.raises(Conflict, match="unresolved"),
    ):
        await service.interactive(rollout_id, "second", "另外一个问题")
    bot.send_message.side_effect = send
    with actor_context_scope(business.owner):
        await service.interactive(rollout_id, "first", "进度？")
    assert bot.planning_requests[-1]["message_id"] == reserved_key
    assert bot.planning_requests[-1]["message"] == first_request["message"]


@pytest.mark.asyncio
async def test_first_bind_write_failure_can_recover_original_provider_session(
    business, replanning_configs, monkeypatch
):
    bot = FakeBot()
    noop(bot)
    service = assemble(business, replanning_configs, bot)
    _, rollout_id = await create(service, business)
    bind = SqlReplanningConversations.bind
    with monkeypatch.context() as patch:
        patch.setattr(
            SqlReplanningConversations,
            "bind",
            lambda *args: (_ for _ in ()).throw(RuntimeError("write failed")),
        )
        with (
            actor_context_scope(business.owner),
            pytest.raises(RuntimeError, match="write failed"),
        ):
            await service.interactive(rollout_id, "bind-retry", "进度？")
    with actor_context_scope(business.owner):
        await service.interactive(rollout_id, "bind-retry", "进度？")
    first, second = bot.planning_requests
    assert first == second
    assert len(bot.keyed) == 1
    assert SqlReplanningConversations.bind is bind


@pytest.mark.asyncio
async def test_collet_conversation_refuses_provider_session_substitution(
    business, replanning_configs
):
    bot = FakeBot()
    noop(bot)
    service = assemble(business, replanning_configs, bot)
    _, rollout_id = await create(service, business)
    with actor_context_scope(business.owner):
        await service.interactive(rollout_id, "first", "进度？")
    bot.send_message.side_effect = None
    bot.send_message.return_value = BotSendResult("new-run", "wrong-session")
    with (
        actor_context_scope(business.owner),
        pytest.raises(Invalid, match="changed.*session"),
    ):
        await service.interactive(rollout_id, "second", "接着问")
    assert bot.get_run.await_count == 1


@pytest.mark.asyncio
async def test_sql_conversation_reservations_are_unique_scoped_and_immutable(online):
    h = online
    history = h.repo.create_collet(h.profile.id, "original task", h.owner)
    port = SqlReplanningConversations(h.repo)
    identity = ExecutionIdentity("planner", "planner-owner", "online")
    first, duplicate = await asyncio.gather(
        *(
            asyncio.to_thread(
                port.reserve, history.collet.id, identity, "same-request", h.owner
            )
            for _ in range(2)
        )
    )
    assert first == duplicate
    with pytest.raises(Conflict, match="unresolved"):
        port.reserve(history.collet.id, identity, "new-request", h.owner)
    port.bind(first, "actual-provider-session")
    port.bind(first, "actual-provider-session")
    restored = SqlReplanningConversations(h.repo).reserve(
        history.collet.id, identity, "new-request", h.owner
    )
    assert restored.session_id == "actual-provider-session"
    with pytest.raises(Conflict, match="cannot change"):
        port.bind(first, "other-session")
    with pytest.raises(Conflict, match="replanning Bot differs"):
        port.reserve(
            history.collet.id,
            replace(identity, bot_id="other-planner"),
            "new-request",
            h.owner,
        )
    axes = h.repo._axes()
    h.repo._axes = lambda: {**axes, "env": "another-environment"}
    with pytest.raises(Missing):
        port.reserve(history.collet.id, identity, "new-request", h.owner)
    h.repo._axes = lambda: {**axes, "avernet_tenant": "another-tenant"}
    with pytest.raises(Missing):
        port.reserve(history.collet.id, identity, "new-request", h.owner)
    h.repo._axes = lambda: axes
    assert h.repo.get_collet(history.collet.id, h.owner).revision == history.revision
