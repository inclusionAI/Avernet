"""Product runtime host-capability assembly and admission behavior."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from injector import Injector

from agentclaw.community.core.repository.protocols.bot import BotRepository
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
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.hosted_rollout_capabilities import (
    AdaptiveProductFeedbackInteraction,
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
    BotSendResult,
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)


class LiveBots:
    def classify_forum_recipient(self, bot_id):
        assert bot_id == "worker"
        return ("live", "creator")


class FakeBot:
    def __init__(self, rerun="build", action="RE_DO", message="retry after feedback"):
        self._rerun = rerun
        self.send_message = AsyncMock(side_effect=self._send_message)
        self.send_and_wait_async = AsyncMock(
            return_value={
                "result": {
                    "content": json.dumps(
                        {
                            "action": action,
                            "message": message,
                            "rerun": [self._rerun] if action == "RE_DO" else [],
                            "patches": [],
                            "request_feedback": False,
                        }
                    )
                }
            }
        )

    async def _send_message(self, *, bot_id, message, metadata, message_id=None):
        return BotSendResult(message_id, f"session-{message_id}")

    api_key_prefix = "prefix"


class FakeSender:
    channels = frozenset({"markdown"})

    def send(self, message, *, channel="markdown"):
        return "message-id"


@pytest.mark.asyncio
async def test_hosted_di_admits_an_online_collet_and_saves_business_rows(business):
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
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
async def test_hosted_redo_feedback_creates_and_dispatches_a_successor(business):
    bot = FakeBot("z_design")
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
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
        stage.status = StatusEnum.RUN_FAILED.value
        stage.error_msg = "runtime failure"
        old_rollout = session.get(ColletRolloutRow, rollouts[0].rollout_id)
        old_rollout.status = StatusEnum.RUN_FAILED.value
        root = session.get(ColletRow, collet.id)
        root.status = StatusEnum.RUN_FAILED.value

    with actor_context_scope(business.owner):
        result = await service.interactive(
            rollouts[0].rollout_id, "redo-hosted-1", "please retry"
        )
        after = await service.query_collet_rollout(collet.id)

    assert result.type.value == "RE_DO"
    bot.send_and_wait_async.assert_awaited_once()
    assert len(after) == 2
    assert after.current_rollout_id != rollouts[0].rollout_id
    assert after[1].stages[0].status is StatusEnum.RUNNING
    assert after[1].stages[1].status is StatusEnum.CREATE
    assert bot.send_message.await_count == 2


@pytest.mark.asyncio
async def test_active_product_feedback_answers_questions_and_stop_is_privileged(
    business,
):
    bot = FakeBot(action="DO_NOTHING", message="会补充新回归测试，请继续关注当前任务。")
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(BotRepository, to=LiveBots())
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
        stopped = await service.interactive(
            rollouts[0].rollout_id,
            "active-feedback-2",
            "停止",
        )
        after = await service.query_collet_rollout(collet.id)

    assert result.type.value == "DO_NOTHING"
    assert result.message == "会补充新回归测试，请继续关注当前任务。"
    bot.send_and_wait_async.assert_awaited_once()
    assert after.current_rollout_id == rollouts[0].rollout_id

    assert stopped.type.value == "SHUTDOWN"
    assert bot.send_and_wait_async.await_count == 1


def test_active_feedback_adapter_answers_comments_and_explicit_stop() -> None:
    bot = FakeBot(action="DO_NOTHING", message="当前任务仍在执行，预计需要补充测试。")
    strategy = AdaptiveStageImprovementStrategy(
        bot, BotRepositoryRolloutIdentity(LiveBots())
    )
    interaction = AdaptiveProductFeedbackInteraction(strategy)
    stage = StageRollout(
        name="build",
        stage_rollout_id=7,
        status=StatusEnum.RUNNING,
        assignee_type="bot",
        assignee_uuid="worker",
        input="{}",
        session_id="session",
        artifacts=[],
        acceptances=[],
        error_msg="",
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
        current=lambda: SimpleNamespace(stages=[stage]),
    )

    async def call(content: str):
        return await interaction.propose(
            snapshot,
            content,
            ActorContext(PrincipalRef("human", "creator"), "test"),
        )

    comment = asyncio.run(call("当前进展如何？"))
    stop = asyncio.run(call("停止"))

    assert comment.type.value == "DO_NOTHING"
    assert comment.message == "当前任务仍在执行，预计需要补充测试。"
    assert stop.type.value == "SHUTDOWN"
    assert bot.send_and_wait_async.await_count == 1


@pytest.mark.asyncio
async def test_stage_improvement_requires_a_typed_bot_proposal():
    bot, identities = FakeBot(), BotRepositoryRolloutIdentity(LiveBots())
    strategy = AdaptiveStageImprovementStrategy(bot, identities)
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
        current=lambda: SimpleNamespace(stages=[stage]),
    )
    proposal = await strategy.propose_adjustment(
        "stage-improvement-agent@1",
        snapshot,
        "please retry",
        SimpleNamespace(principal_type="human", principal_id="creator"),
    )
    assert proposal.type.value == "RE_DO"
    assert proposal.rerun == ("build",)
    assert bot.send_and_wait_async.await_args.kwargs["bot_id"] == "worker:creator"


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
    business, monkeypatch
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
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "message_id": json.loads(request.content)["message_id"],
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
