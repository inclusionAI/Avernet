"""Product runtime host-capability assembly and admission behavior."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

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
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    AdaptiveStageImprovementStrategy,
    BotRepositoryRolloutIdentity,
    OpenApiProgressEvidence,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CompiledStage,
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
        output = json.loads(bot.send_and_wait_async.return_value["result"]["content"])
        output["stages"][1].update(
            action="RE_DO", adjustment="repeat build under unchanged instructions"
        )
        bot.send_and_wait_async.return_value = {"result": {"content": output}}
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
    bot.send_and_wait_async.assert_awaited_once()
    assert (
        bot.send_and_wait_async.await_args.kwargs["bot_id"]
        == "todo-planner:planner-owner"
    )
    assert len(after) == 2
    assert after.current_rollout_id != rollouts[0].rollout_id
    assert after[1].stages[0].status is StatusEnum.RUNNING
    assert after[1].stages[1].status is StatusEnum.CREATE
    assert bot.send_message.await_count == 2
    assert "Stage z_design：" in after[1].stages[0].input
    assert "repair the failed step" in after[1].stages[0].input
    assert "resolve the reported failure" not in after[1].stages[0].input
    assert "please retry" in after[1].stages[0].input
    assert after[1].stages[0].session_id == rollouts[0].stages[0].session_id
    assert (
        bot.send_message.await_args.kwargs["metadata"]["session_id"]
        == rollouts[0].stages[0].session_id
    )
    actions = json.loads(after[1].content)["stage_adjustments"]
    assert [s["type"] for s in actions] == [
        "OPTIMIZE",
        "RE_DO" if mixed else "DO_NOTHING",
    ]
    assert "Stage a_build：" not in json.loads(after[1].content)["instruction"]

    # Receipt replay does not call the planner or dispatch another generation.
    with actor_context_scope(business.owner):
        replay = await service.interactive(
            rollouts[0].rollout_id, "redo-hosted-1", "please retry"
        )
    assert replay == result
    assert bot.send_and_wait_async.await_count == 1
    assert bot.send_message.await_count == 2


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
        ContextCollabValidationError,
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
        if status is not StatusEnum.ACCEPTANCE_SUCCEED and action == "DO_NOTHING":
            with pytest.raises(
                ContextCollabValidationError, match="failed tasks require"
            ):
                await service.interactive(
                    before[0].rollout_id, "action-feedback-1", feedback
                )
            assert len(await service.query_collet_rollout(collet.id)) == 1
            assert (
                business.repo.replay(
                    "action-feedback-1",
                    "interactive",
                    {"rollout_id": before[0].rollout_id, "content": feedback},
                    business.owner,
                )
                is None
            )
            return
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
    assert bot.send_and_wait_async.await_count == (0 if action == "SHUTDOWN" else 1)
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
    assert bot.send_message.await_count == (2 if rerun else 1)
    if rerun:
        # Fresh workflow, not unsupported selective evidence reuse.
        assert after[1].stages[0].status is StatusEnum.RUNNING
        assert after[1].stages[1].status is StatusEnum.CREATE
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
        bot.send_and_wait_async.assert_not_awaited()
        bot.send_message.assert_awaited_once()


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
    bot.send_and_wait_async.assert_awaited_once()
    call = bot.send_and_wait_async.await_args.kwargs
    assert call["bot_id"] == "todo-planner:planner-owner"
    assert "请注意补充新回归测试" in call["message"]
    assert "当前任务尚未验收成功" in call["message"]
    assert len(unchanged) == 1
    assert unchanged.current_rollout_id == rollouts[0].rollout_id
    assert unchanged[0].stages == rollouts[0].stages
    assert not unchanged.stopped
    bot.send_message.assert_awaited_once()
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
    bot.send_and_wait_async.assert_awaited_once()
    assert (
        bot.send_and_wait_async.await_args.kwargs["bot_id"]
        == "todo-planner:planner-owner"
    )
    assert len(after) == 2
    assert after.current_rollout_id != before.current_rollout_id
    assert after[1].stages[0].stage_rollout_id != stage.stage_rollout_id
    assert after[1].stages[0].status is StatusEnum.RUNNING
    assert bot.send_message.await_count == (1 if status is StatusEnum.CREATE else 2)
    call = bot.send_message.await_args.kwargs
    assert "message_id" not in call
    assert "请补充新的回归测试" in call["message"]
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
async def test_stage_improvement_requires_a_typed_bot_proposal():
    bot, identities = FakeBot(), BotRepositoryRolloutIdentity(LiveBots())
    configs = Mock()
    configs.get_by_name.return_value = SimpleNamespace(
        config_type="single_string", config_value=json.dumps("todo-planner")
    )
    strategy = AdaptiveStageImprovementStrategy(bot, identities, configs, "pre")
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
        collet=SimpleNamespace(id=1),
        current_rollout_id=2,
        specs=(spec,),
        current=lambda: SimpleNamespace(
            stages=[stage],
            status=StatusEnum.RUN_FAILED,
            rollout_id=2,
            content="build a feature",
        ),
    )
    proposal = await strategy.propose_adjustment(
        "stage-improvement-agent@1",
        snapshot,
        "please retry",
        SimpleNamespace(principal_type="human", principal_id="creator"),
    )
    assert proposal.type.value == "OPTIMIZE"
    assert proposal.rerun == ("build",)
    assert (
        bot.send_and_wait_async.await_args.kwargs["bot_id"]
        == "todo-planner:planner-owner"
    )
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
        assert "message_id" not in json.loads(request.content)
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
    "status,action",
    [
        (StatusEnum.RUN_FAILED, "DO_NOTHING"),
        (StatusEnum.RUN_FAILED, "SHUTDOWN"),
        (StatusEnum.ACCEPTANCE_FAILED, "SHUTDOWN"),
        (StatusEnum.ACCEPTANCE_SUCCEED, "SHUTDOWN"),
        (StatusEnum.RUNNING, "SHUTDOWN"),
        (StatusEnum.RUN_FINISHED, "SHUTDOWN"),
    ],
)
async def test_invalid_planning_output_writes_no_receipt_or_successor(
    business, replanning_configs, status, action
):
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabValidationError,
    )

    bot = FakeBot("z_design", ("z_design", "a_build"))
    valid = bot.send_and_wait_async.return_value
    invalid = json.loads(valid["result"]["content"])
    if action == "SHUTDOWN":
        invalid.update(
            action=action, adjustment="planner thinks completion is impossible"
        )
        invalid["stages"][0].update(action=action, adjustment="planner elects to stop")
    else:
        invalid.update(action="DO_NOTHING", adjustment="")
        for stage in invalid["stages"]:
            stage.update(action="DO_NOTHING", adjustment="")
    bot.send_and_wait_async.return_value = {"result": {"content": json.dumps(invalid)}}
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
        error = (
            "explicit user request" if action == "SHUTDOWN" else "failed tasks require"
        )
        with pytest.raises(ContextCollabValidationError, match=error):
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
        bot.send_message.assert_awaited_once()
        # No accepted receipt exists: retrying the UUID can consume a valid plan.
        bot.send_and_wait_async.return_value = valid
        result = await service.interactive(
            before[0].rollout_id, "invalid-plan-1", "please repair"
        )
        repaired = await service.query_collet_rollout(collet.id)
    assert result.type.value == "OPTIMIZE"
    assert len(repaired) == 2
    assert bot.send_and_wait_async.await_count == 2
    assert bot.send_message.await_count == 2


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
    bot.send_and_wait_async.assert_not_awaited()
    bot.send_message.assert_awaited_once()
