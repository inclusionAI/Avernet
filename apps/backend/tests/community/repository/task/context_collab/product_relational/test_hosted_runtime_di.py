"""Product runtime host-capability assembly and admission behavior."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from injector import Injector

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    AdaptiveStageImprovementStrategy,
    BotRepositoryRolloutIdentity,
    OpenApiProgressEvidence,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    Adjustment,
    CompiledStage,
    RolloutInteractionPort,
    SessionRoute,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    StageRolloutRow,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)


from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeBot,
    LiveBots,
    FakeSender,
)


@pytest.mark.asyncio
async def test_hosted_di_admits_an_online_collet_and_saves_business_rows(
    business, replanning_configs
):
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=FakeBot())
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(DatabasePlugin, to=business.db)
    service = injector.get(ProductProfileServiceProtocol)

    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("coding", business.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")

    assert collet.id > 0
    assert collet.content == "build a feature"
    assert collet.status is StatusEnum.RUNNING
    injector.get(OpenApiBotDeliveryPort).send_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize(
    "status", [StatusEnum.RUN_FAILED, StatusEnum.ACCEPTANCE_FAILED]
)
async def test_hosted_replan_feedback_creates_and_dispatches_a_successor(
    business, replanning_configs, status, mixed
):
    bot = FakeBot("z_design", ("z_design", "a_build"))
    if mixed:
        output = json.loads(bot.get_run.return_value["result"]["content"])
        output["stages"][1].update(
            action="RE_DO", adjustment="repeat build under unchanged instructions"
        )
        bot.get_run.return_value = {
            "status": "COMPLETED",
            "result": {"content": output},
        }
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot)
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(DatabasePlugin, to=business.db)
    service = injector.get(ProductProfileServiceProtocol)

    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("coding", business.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        rollouts = await service.query_collet_rollout(collet.id)
        stage_id = rollouts[0].stages[0].stage_rollout_id

    with business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, stage_id)
        stage.status = status.value
        stage.error_msg = "runtime failure"
        old_rollout = session.get(ColletRolloutRow, rollouts[0].rollout_id)
        old_rollout.status = status.value
        root = session.get(ColletRow, collet.id)
        root.status = status.value

    with actor_context_scope(business.owner):
        result = await service.interactive(
            rollouts[0].rollout_id, "redo-hosted-1", "please retry"
        )
        after = await service.query_collet_rollout(collet.id)

    assert result.type.value == "OPTIMIZE"
    bot.get_run.assert_awaited_once()
    assert bot.planning_requests[-1]["bot_id"] == "todo-planner:planner-owner"
    assert len(after) == 2
    assert after.current_rollout_id != rollouts[0].rollout_id
    assert after[1].stages[0].status is StatusEnum.RUNNING
    assert after[1].stages[1].status is StatusEnum.CREATE
    assert bot.send_message.await_count - len(bot.planning_requests) == 2
    assert "Stage z_design：" in after[1].stages[0].input
    assert "repair the failed step" in after[1].stages[0].input
    assert "resolve the reported failure" not in after[1].stages[0].input
    assert "please retry" not in after[1].stages[0].input
    assert after[1].stages[0].session_id == rollouts[0].stages[0].session_id
    assert (
        bot.send_message.await_args.kwargs["metadata"]["session_id"]
        == rollouts[0].stages[0].session_id
    )
    actions = json.loads(after[1].content)["stage_adjustments"]
    # a_build has not passed acceptance, so the cascade repair floors its
    # DO_NOTHING verdict to RE_DO with the fixed fallback text even when the
    # planner itself left it untouched.
    assert [(s["type"], s["adjustment"]) for s in actions] == [
        ("OPTIMIZE", "repair the failed step"),
        (
            "RE_DO",
            "repeat build under unchanged instructions" if mixed else "重做",
        ),
    ]
    assert "Stage a_build：" not in json.loads(after[1].content)["instruction"]

    # Receipt replay does not call the planner or dispatch another generation.
    with actor_context_scope(business.owner):
        replay = await service.interactive(
            rollouts[0].rollout_id, "redo-hosted-1", "please retry"
        )
    assert replay == result
    assert bot.get_run.await_count == 1
    assert bot.send_message.await_count - len(bot.planning_requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["DO_NOTHING", "OPTIMIZE", "RE_DO", "SHUTDOWN"])
@pytest.mark.parametrize(
    "status",
    [
        StatusEnum.ACCEPTANCE_SUCCEED,
        StatusEnum.ACCEPTANCE_FAILED,
        StatusEnum.RUN_FAILED,
    ],
)
async def test_product_replanning_actions_commit_stage_intent_and_replay(
    business, replanning_configs, action, status
):
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabVersionConflict,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
        RolloutEngine,
    )

    feedback = "请停止这个任务" if action == "SHUTDOWN" else "评估后处理"
    bot = FakeBot("a_build", ("z_design", "a_build"), action)
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot)
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(DatabasePlugin, to=business.db)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile(
            "action-feedback", business.stages
        )
        collet = await service.create_product_collet(profile.id, "build a feature")
        before = await service.query_collet_rollout(collet.id)
    with business.db.orm_session() as session:
        for stage in session.query(StageRolloutRow).filter_by(
            collet_rollout_id=before[0].rollout_id
        ):
            stage.status = (
                status if stage.name == "a_build" else StatusEnum.ACCEPTANCE_SUCCEED
            ).value
        session.get(ColletRolloutRow, before[0].rollout_id).status = status.value
        session.get(ColletRow, collet.id).status = status.value
    with actor_context_scope(business.owner):
        result = await service.interactive(
            before[0].rollout_id, "action-feedback-1", feedback
        )
        after = await service.query_collet_rollout(collet.id)
        replay = await service.interactive(
            before[0].rollout_id, "action-feedback-1", feedback
        )
        receipt = business.repo.replay(
            "action-feedback-1",
            "interactive",
            {"rollout_id": before[0].rollout_id, "content": feedback},
            business.owner,
        )
    assert bot.get_run.await_count == (0 if action == "SHUTDOWN" else 1)
    assert result.type.value == action
    assert replay == result
    expected = [
        {"stage": "z_design", "type": "DO_NOTHING", "adjustment": ""},
        {
            "stage": "a_build",
            "type": action,
            "adjustment": {
                "DO_NOTHING": "",
                "OPTIMIZE": "repair the failed step",
                "RE_DO": "retry under unchanged instructions after the transient failure",
                "SHUTDOWN": "stop the workflow as explicitly requested by the user",
            }[action],
        },
    ]
    if action == "SHUTDOWN":
        # An explicit stop bypasses planning; do not fabricate Stage decisions.
        assert "stage_adjustments" not in receipt
    else:
        assert receipt["stage_adjustments"] == expected
    rerun = action in {"OPTIMIZE", "RE_DO"}
    assert len(after) == (2 if rerun else 1)
    assert after[0].status is status
    assert bot.send_message.await_count - len(bot.planning_requests) == (
        2 if rerun else 1
    )
    if rerun:
        # The accepted design keeps its carried evidence and session instead
        # of a fresh dispatch, so the downstream build runs on it immediately.
        assert after[1].stages[0].status is StatusEnum.ACCEPTANCE_SUCCEED
        assert after[1].stages[0].session_id == before[0].stages[0].session_id
        assert after[1].stages[0].input == before[0].stages[0].input
        assert after[1].stages[1].status is StatusEnum.RUNNING
        call = bot.send_message.await_args.kwargs
        assert "Stage a_build" in call["message"]
        assert "Stage z_design" not in call["message"]
        iteration = json.loads(after[1].content)
        assert iteration["stage_adjustments"] == expected
        assert iteration["previous_context"] == "build a feature"
        if action == "OPTIMIZE":
            assert "Stage a_build：" in iteration["instruction"]
            assert "Stage z_design：" not in iteration["instruction"]
        else:
            assert iteration["instruction"] == ""
    else:
        assert after.current_rollout_id == before[0].rollout_id
    assert after.stopped is (action == "SHUTDOWN")
    if action == "SHUTDOWN":
        # A fresh repository/service still reconstructs the committed stop.
        fresh = Injector([ProductProfileRuntimeModule()], auto_bind=False)
        for contract, provider in (
            (BotRepository, LiveBots()),
            (TaskConfigRepositoryProtocol, replanning_configs),
            (OpenApiBotDeliveryPort, bot),
            (NotifyMessagesProvider, FakeSender()),
            (DatabasePlugin, business.db),
        ):
            fresh.binder.bind(contract, to=provider)
        with actor_context_scope(business.owner):
            service2 = fresh.get(ProductProfileServiceProtocol)
            assert (await service2.query_collet_rollout(collet.id)).stopped
            await fresh.get(RolloutEngine).advance(collet.id, business.owner)
            with pytest.raises(ContextCollabVersionConflict, match="stopped"):
                await service2.interactive(
                    before[0].rollout_id, "after-stop", "再次评估"
                )
            assert (
                await service2.interactive(
                    before[0].rollout_id, "action-feedback-1", feedback
                )
                == result
            )
        bot.get_run.assert_not_awaited()
        assert bot.send_message.await_count - len(bot.planning_requests) == 1


@pytest.mark.asyncio
async def test_active_product_feedback_uses_planner_for_noop_and_replays_receipt(
    business, replanning_configs
):
    bot = FakeBot("z_design", ("z_design", "a_build"), "DO_NOTHING")
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot)
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(DatabasePlugin, to=business.db)
    service = injector.get(ProductProfileServiceProtocol)

    with actor_context_scope(business.owner):
        profile = await service.create_product_profile(
            "active-feedback", business.stages
        )
        collet = await service.create_product_collet(profile.id, "build a feature")
        rollouts = await service.query_collet_rollout(collet.id)
        result = await service.interactive(
            rollouts[0].rollout_id,
            "active-feedback-1",
            "请注意补充新回归测试",
        )
        replay = await service.interactive(
            rollouts[0].rollout_id,
            "active-feedback-1",
            "请注意补充新回归测试",
        )
        unchanged = await service.query_collet_rollout(collet.id)
        stopped = await service.interactive(
            rollouts[0].rollout_id,
            "active-feedback-2",
            "停止",
        )
        after = await service.query_collet_rollout(collet.id)

    assert result.type.value == "DO_NOTHING"
    assert "retry after feedback" in result.message
    assert replay == result
    bot.get_run.assert_awaited_once()
    call = bot.planning_requests[-1]
    assert call["bot_id"] == "todo-planner:planner-owner"
    assert "请注意补充新回归测试" in call["message"]
    assert call["message"] == (
        "用户针对当前任务有如下互动反馈，请决策并回复用户：\n"
        f"任务信息：collet_id={collet.id}，任务描述=build a feature\n"
        "用户互动信息: 请注意补充新回归测试"
    )
    assert len(unchanged) == 1
    assert unchanged.current_rollout_id == rollouts[0].rollout_id
    assert unchanged[0].stages == rollouts[0].stages
    assert not unchanged.stopped
    assert bot.send_message.await_count - len(bot.planning_requests) == 1
    assert stopped.type.value == "SHUTDOWN"
    assert after.stopped


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", [StatusEnum.CREATE, StatusEnum.RUNNING, StatusEnum.RUN_FINISHED]
)
@pytest.mark.parametrize("action", ["OPTIMIZE", "RE_DO"])
async def test_active_product_feedback_can_replan_and_dispatch_a_successor(
    business, replanning_configs, status, action
):
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
        RolloutEngine,
    )

    bot = FakeBot("z_design", ("z_design", "a_build"), action)
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for contract, provider in (
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, bot),
        (NotifyMessagesProvider, FakeSender()),
        (DatabasePlugin, business.db),
    ):
        injector.binder.bind(contract, to=provider)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("live-replan", business.stages)
        if status is StatusEnum.CREATE:
            # Persist a real graph that has not reached its first dispatch yet.
            collet = business.repo.create_collet(
                profile.id, "build a feature", business.owner
            ).collet
        else:
            collet = await service.create_product_collet(profile.id, "build a feature")
        if status is StatusEnum.RUN_FINISHED:
            await injector.get(RolloutEngine).advance(collet.id, business.owner)
        before = await service.query_collet_rollout(collet.id)
        stage = before[0].stages[0]
        assert stage.status is status
        old_run_id = bot.runs[stage.session_id] if stage.session_id else ""
        result = await service.interactive(
            before[0].rollout_id, "live-replan-1", "请补充新的回归测试"
        )
        after = await service.query_collet_rollout(collet.id)
        replay = await service.interactive(
            before[0].rollout_id, "live-replan-1", "请补充新的回归测试"
        )
        pending = business.repo.pending_intents()

    assert result.type.value == action
    assert replay == result
    bot.get_run.assert_awaited_once()
    assert bot.planning_requests[-1]["bot_id"] == "todo-planner:planner-owner"
    assert len(after) == 2
    assert after.current_rollout_id != before.current_rollout_id
    assert after[1].stages[0].stage_rollout_id != stage.stage_rollout_id
    assert after[1].stages[0].status is StatusEnum.RUNNING
    assert bot.send_message.await_count - len(bot.planning_requests) == (
        1 if status is StatusEnum.CREATE else 2
    )
    call = bot.send_message.await_args.kwargs
    assert "message_id" not in call
    assert "请补充新的回归测试" not in call["message"]
    if action == "OPTIMIZE" and stage.session_id:
        assert call["metadata"]["session_id"] == stage.session_id
        assert after[1].stages[0].session_id == stage.session_id
    else:
        assert "session_id" not in call["metadata"]
        assert after[1].stages[0].session_id != stage.session_id
        assert "build a feature" in call["message"]
    assert bot.runs[after[1].stages[0].session_id] != old_run_id
    assert [
        intent["route"]["run_id"] for intent in pending if intent["kind"] == "cancel"
    ] == ([old_run_id] if old_run_id else [])


@pytest.mark.asyncio
async def test_stage_improvement_requires_a_typed_bot_proposal(business):
    bot, identities = FakeBot(), BotRepositoryRolloutIdentity(LiveBots())
    configs = Mock()
    configs.get_by_name.return_value = SimpleNamespace(
        config_type="single_string", config_value=json.dumps("todo-planner")
    )
    from agentclaw.community.core.task.context_collab.l6_products.persistence.replanning_conversations import (
        SqlReplanningConversations,
    )

    profile = business.repo.create_profile(
        "planner-direct", business.composition, business.stages, business.owner
    )
    persisted = business.repo.create_collet(
        profile.id, "build a feature", business.owner
    )
    strategy = AdaptiveStageImprovementStrategy(
        bot, identities, configs, "pre", SqlReplanningConversations(business.repo)
    )
    stage = StageRollout(
        name="build",
        stage_rollout_id=7,
        status=StatusEnum.RUN_FAILED,
        assignee_type="bot",
        assignee_uuid="worker",
        input="{}",
        session_id="session",
        artifacts=[],
        acceptances=[],
        error_msg="runtime failure",
    )
    spec = CompiledStage(
        "build",
        (AgentRef("bot", "worker"),),
        (),
        ("tests pass",),
    )
    snapshot = SimpleNamespace(
        collet=persisted.collet,
        current_rollout_id=persisted.current_rollout_id,
        specs=(spec,),
        current=lambda: SimpleNamespace(
            stages=[stage],
            status=StatusEnum.RUN_FAILED,
            rollout_id=persisted.current_rollout_id,
            content="build a feature",
        ),
    )
    proposal = await strategy.propose_adjustment(
        "stage-improvement-agent@1",
        snapshot,
        "please retry",
        business.owner,
    )
    assert proposal.type.value == "OPTIMIZE"
    assert proposal.rerun == ("build",)
    assert bot.planning_requests[-1]["bot_id"] == "todo-planner:planner-owner"
    configs.get_by_name.assert_called_once_with(
        env="pre", config_name="to_do_task_re_plan_bot"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "principal_type,principal_id",
    [("human", "creator"), ("human", "collaborator"), ("bot", "worker")],
)
async def test_evidence_accepts_any_user_or_allocated_bot_with_real_artifacts(
    principal_type,
    principal_id,
):
    evidence = OpenApiProgressEvidence()
    route = SessionRoute("openapi_bot", "session", "worker", "creator", "online", "run")
    context = SimpleNamespace(
        source="product_progress",
        actor=PrincipalRef(principal_type, principal_id),
        accountable_principal_ref=(
            PrincipalRef("human", "creator") if principal_type == "bot" else None
        ),
    )
    acceptance = AcceptanceResult("tests pass", True, "")
    artifact = Artifact(
        "acceptance-evidence", "result", ArtifactContentText("tests passed")
    )

    await evidence.verify(
        "trusted-evidence/v1",
        route,
        ("tests pass",),
        [artifact],
        [acceptance],
        context,
    )

    # Acceptance content is trusted: missing artifacts no longer invalidates the fact.
    await evidence.verify(
        "trusted-evidence/v1", route, ("tests pass",), [], [acceptance], context
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actor,source,accountable",
    [
        (PrincipalRef("human", "creator"), "api", None),
        (
            PrincipalRef("bot", "another-bot"),
            "product_progress",
            PrincipalRef("human", "creator"),
        ),
        (PrincipalRef("bot", "worker"), "product_progress", None),
        (
            PrincipalRef("bot", "worker"),
            "product_progress",
            PrincipalRef("bot", "creator"),
        ),
    ],
)
async def test_evidence_rejects_untrusted_report_identity(actor, source, accountable):
    from agentclaw.community.core.errors import Forbidden

    evidence = OpenApiProgressEvidence()
    route = SessionRoute("openapi_bot", "session", "worker", "creator", "online", "run")
    context = ActorContext(actor, source, accountable_principal_ref=accountable)
    with pytest.raises(Forbidden):
        await evidence.verify(
            "trusted-evidence/v1", route, ("tests pass",), [], [], context
        )


def test_identity_exposes_live_bot_and_owner():
    identity = BotRepositoryRolloutIdentity(LiveBots()).resolve(
        AgentRef("bot", "worker"), None
    )
    assert identity.bot_id == "worker"
    assert identity.owner_id == "creator"
    assert identity.lifecycle_stage == "online"


@pytest.mark.asyncio
async def test_avernet_assembles_named_delivery_and_creates_real_collet(
    business, monkeypatch, replanning_configs
):
    from functools import partial
    from unittest.mock import Mock

    import httpx

    from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
        L1OpenApiBotDelivery,
    )
    from agentclaw.community.di.modules import config_module
    from agentclaw.community.di.modules.openapi_bot_config_module import (
        OpenApiBotConfigModule,
    )
    from agentclaw.community.di.modules.task import product_bot_delivery
    from agentclaw.community.plugin_api.secret_resolver import SecretResolver

    monkeypatch.setattr(
        config_module,
        "read_user_config",
        lambda: {
            "openapi_bot": {
                "base_url": "https://baas.example",
                "api_key_secret": "test",
            }
        },
    )
    monkeypatch.setattr(product_bot_delivery, "get_current_env", lambda: "pre")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/openapi/v1/messages"
        assert request.headers["authorization"] == "Bearer resolved-product-key"
        assert UUID(json.loads(request.content)["message_id"]).version == 4
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "message_id": str(uuid4()),
                    "session_id": "actual-session",
                },
            },
        )

    monkeypatch.setattr(
        product_bot_delivery,
        "L1OpenApiBotDelivery",
        partial(
            L1OpenApiBotDelivery,
            transport=httpx.MockTransport(handler),
        ),
    )
    injector = Injector(
        [
            OpenApiBotConfigModule(),
            product_bot_delivery.ProductBotDeliveryModule(use_secret_names=True),
            ProductProfileRuntimeModule(),
        ],
        auto_bind=False,
    )
    resolver = Mock()
    resolver.get_secret.return_value = SimpleNamespace(
        secret_value="resolved-product-key"
    )
    injector.binder.bind(SecretResolver, to=resolver)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(DatabasePlugin, to=business.db)
    service = injector.get(ProductProfileServiceProtocol)
    resolver.get_secret.assert_not_called()

    with actor_context_scope(business.owner):
        profile = await service.create_product_profile(
            "configured-delivery", business.stages
        )
        collet = await service.create_product_collet(profile.id, "build a feature")

    assert collet.status is StatusEnum.RUNNING
    assert len(requests) == 1
    resolver.get_secret.assert_called_once_with("test")
    with business.db.orm_session() as session:
        stage = (
            session.query(StageRolloutRow)
            .join(
                ColletRolloutRow,
                StageRolloutRow.collet_rollout_id == ColletRolloutRow.id,
            )
            .filter(ColletRolloutRow.collet_id == collet.id)
            .order_by(StageRolloutRow.id)
            .first()
        )
        assert stage.session_id == "actual-session"
        assert stage.status == "RUNNING"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        StatusEnum.RUN_FAILED,
        StatusEnum.ACCEPTANCE_FAILED,
        StatusEnum.ACCEPTANCE_SUCCEED,
        StatusEnum.RUNNING,
        StatusEnum.RUN_FINISHED,
    ],
)
async def test_unauthorized_planner_shutdown_writes_no_receipt_or_successor(
    business, replanning_configs, status
):
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabValidationError,
    )

    bot = FakeBot("z_design", ("z_design", "a_build"))
    valid = bot.get_run.return_value
    invalid = json.loads(valid["result"]["content"])
    invalid.update(
        action="SHUTDOWN", adjustment="planner thinks completion is impossible"
    )
    invalid["stages"][0].update(action="SHUTDOWN", adjustment="planner elects to stop")
    bot.get_run.return_value = {
        "status": "COMPLETED",
        "result": {"content": json.dumps(invalid)},
    }
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot)
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(DatabasePlugin, to=business.db)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile(
            "invalid-planning", business.stages
        )
        collet = await service.create_product_collet(profile.id, "build a feature")
        initial = await service.query_collet_rollout(collet.id)
    with business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, initial[0].stages[0].stage_rollout_id)
        stage.status = status.value
        stage.error_msg = "runtime failure"
        session.get(ColletRolloutRow, initial[0].rollout_id).status = status.value
        session.get(ColletRow, collet.id).status = status.value
    with actor_context_scope(business.owner):
        before = await service.query_collet_rollout(collet.id)
        with pytest.raises(ContextCollabValidationError, match="explicit user request"):
            await service.interactive(
                before[0].rollout_id, "invalid-plan-1", "please repair"
            )
        after = await service.query_collet_rollout(collet.id)
        assert len(after) == 1
        assert after.current_rollout_id == before.current_rollout_id
        assert after.revision == before.revision
        assert not after.stopped
        assert (
            business.repo.replay(
                "invalid-plan-1",
                "interactive",
                {"rollout_id": before[0].rollout_id, "content": "please repair"},
                business.owner,
            )
            is None
        )
        assert after[0].stages[0].error_msg == "runtime failure"
        assert bot.send_message.await_count - len(bot.planning_requests) == 1
        # No accepted receipt exists: retrying the UUID can consume a valid plan.
        bot.get_run.return_value = valid
        result = await service.interactive(
            before[0].rollout_id, "invalid-plan-1", "please repair"
        )
        repaired = await service.query_collet_rollout(collet.id)
    assert result.type.value == "OPTIMIZE"
    assert len(repaired) == 2
    assert bot.get_run.await_count == 2
    assert bot.send_message.await_count - len(bot.planning_requests) == 2


@pytest.mark.asyncio
async def test_request_shutdown_commits_stop_before_one_best_effort_notification(
    business, replanning_configs
):
    from sqlalchemy import text as sql
    from sqlalchemy.exc import IntegrityError

    class RecordingInteraction:
        def __init__(self):
            self.calls = []

        async def propose(self, snapshot, content, context):
            self.calls.append((snapshot, content, context))
            assert (await service.query_collet_rollout(snapshot.collet.id)).stopped
            return Adjustment(AdjustTypeEnum.DO_NOTHING, "ignored")

    interaction = RecordingInteraction()
    bot = FakeBot("z_design", ("z_design", "a_build"))
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for contract, provider in (
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, bot),
        (NotifyMessagesProvider, FakeSender()),
        (DatabasePlugin, business.db),
        (RolloutInteractionPort, interaction),
    ):
        injector.binder.bind(contract, to=provider)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("request-stop", business.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")

    with business.db.orm_session() as session:
        session.execute(
            sql("""CREATE TRIGGER reject_requested_stop BEFORE INSERT ON ac_context_collab_event
            WHEN NEW.event_kind = 'product_runtime.stopped'
            BEGIN SELECT RAISE(ABORT, 'requested stop write failed'); END""")
        )
    with actor_context_scope(business.owner):
        with pytest.raises(IntegrityError, match="requested stop write failed"):
            await service.request_shutdown(collet.id, "todo_cancel:todo_1:v1")
        assert not (await service.query_collet_rollout(collet.id)).stopped
    assert interaction.calls == []

    with business.db.orm_session() as session:
        session.execute(sql("DROP TRIGGER reject_requested_stop"))
    with actor_context_scope(business.owner):
        result = await service.request_shutdown(collet.id, "todo_cancel:todo_1:v1")
        replay = await service.request_shutdown(collet.id, "todo_cancel:todo_1:v1")

    assert result.stopped and replay.stopped
    with actor_context_scope(business.owner):
        stopped = await service.query_collet_rollout(collet.id)
        assert stopped.stopped
        assert stopped[0].status is StatusEnum.RUN_FAILED
        assert stopped[0].stages[0].status is StatusEnum.RUNNING
    with business.db.orm_session() as session:
        assert session.get(ColletRow, collet.id).status == StatusEnum.RUN_FAILED.value
        assert (
            session.get(ColletRolloutRow, stopped.current_rollout_id).status
            == StatusEnum.RUN_FAILED.value
        )
    assert len(interaction.calls) == 1
    assert interaction.calls[0][0].stopped is False
    assert interaction.calls[0][1] == EXPLICIT_STOP_COMMAND


@pytest.mark.asyncio
async def test_stop_fact_write_failure_rolls_back_receipt_and_allows_same_uuid_retry(
    business, replanning_configs
):
    from sqlalchemy import text as sql
    from sqlalchemy.exc import IntegrityError

    bot = FakeBot("z_design", ("z_design", "a_build"), "SHUTDOWN")
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for contract, provider in (
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, bot),
        (NotifyMessagesProvider, FakeSender()),
        (DatabasePlugin, business.db),
    ):
        injector.binder.bind(contract, to=provider)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("rollback-stop", business.stages)
        collet = await service.create_product_collet(profile.id, "build a feature")
        before = await service.query_collet_rollout(collet.id)
    with business.db.orm_session() as session:
        session.get(
            StageRolloutRow, before[0].stages[0].stage_rollout_id
        ).status = "RUN_FAILED"
        session.get(ColletRolloutRow, before[0].rollout_id).status = "RUN_FAILED"
        session.get(ColletRow, collet.id).status = "RUN_FAILED"
        session.execute(
            sql("""CREATE TRIGGER reject_stop BEFORE INSERT ON ac_context_collab_event
            WHEN NEW.event_kind = 'product_runtime.stopped'
            BEGIN SELECT RAISE(ABORT, 'stop write failed'); END""")
        )
    payload = {"rollout_id": before[0].rollout_id, "content": "请停止这个任务"}
    with actor_context_scope(business.owner):
        with pytest.raises(IntegrityError, match="stop write failed"):
            await service.interactive(
                before[0].rollout_id, "rollback-stop-1", "请停止这个任务"
            )
        after = await service.query_collet_rollout(collet.id)
        assert not after.stopped
        assert after.revision == before.revision
        assert len(after) == 1
        assert (
            business.repo.replay(
                "rollback-stop-1", "interactive", payload, business.owner
            )
            is None
        )
    with business.db.orm_session() as session:
        session.execute(sql("DROP TRIGGER reject_stop"))
    with actor_context_scope(business.owner):
        result = await service.interactive(
            before[0].rollout_id, "rollback-stop-1", "请停止这个任务"
        )
        assert result.type.value == "SHUTDOWN"
        assert (await service.query_collet_rollout(collet.id)).stopped
        assert (
            business.repo.replay(
                "rollback-stop-1", "interactive", payload, business.owner
            )["type"]
            == "SHUTDOWN"
        )
    bot.get_run.assert_not_awaited()
    assert bot.send_message.await_count - len(bot.planning_requests) == 1
