"""Random candidate dispatch and cross-owner routing through real SQL and DI."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from injector import Injector

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    EventTypeEnum as E,
)
from agentclaw.community.core.task.context_collab.l5_methods import rollout_engine
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_engine import (
    RolloutEngine,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    EventRow,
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
    FakeBot,
    FakeSender,
)


def candidates_yaml(candidates):
    return (
        "stages:\n  - name: build\n    candidates: "
        + json.dumps([{"type": "bot", "uuid": candidate} for candidate in candidates])
        + "\n    depends_on: []\n    acceptance: {condition: tests pass}\n"
    )


def assemble(business, configs, candidates, *, bot=None):
    bots = Mock(spec=BotRepository)
    owners = {
        "worker-a": "creator",
        "worker-b": "other-owner",
        "todo-planner": "planner-owner",
    }
    bots.classify_forum_recipient.side_effect = lambda bot_id: (
        ("live", owners[bot_id]) if bot_id in owners else ("missing", None)
    )
    bots.list_matches_by_current_owner.side_effect = lambda bot_id, owner_id: (
        [{"bot_id": bot_id, "owner_id": owner_id}]
        if owners.get(bot_id) == owner_id
        else []
    )
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=business.db)
    injector.binder.bind(BotRepository, to=bots)
    injector.binder.bind(TaskConfigRepositoryProtocol, to=configs)
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot or FakeBot())
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    return injector, bots, candidates_yaml(candidates)


@pytest.mark.asyncio
@pytest.mark.parametrize("selected_index", [0, 1])
async def test_random_choice_sees_every_valid_bot_and_excludes_invalid_ones(
    business, replanning_configs, monkeypatch, selected_index
):
    injector, bots, stages = assemble(
        business,
        replanning_configs,
        ["missing", "worker-a", "worker-b:other-owner", "worker-b:wrong-owner"],
    )
    choose = Mock(side_effect=lambda pool: pool[selected_index])
    monkeypatch.setattr(rollout_engine, "choice", choose)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("random", stages)
        collet = await service.create_product_collet(profile.id, "build it")
        saved = injector.get(RolloutRepository).get_collet(collet.id)
    choose.assert_called_once_with(
        [AgentRef("bot", "worker-a"), AgentRef("bot", "worker-b:other-owner")]
    )
    expected_bot = ("worker-a", "worker-b")[selected_index]
    expected_owner = ("creator", "other-owner")[selected_index]
    route = saved.records[0].route
    assert (route.bot_id, route.owner_id) == (expected_bot, expected_owner)
    assert saved.current().stages[0].assignee_uuid == expected_bot
    call = injector.get(OpenApiBotDeliveryPort).send_message.await_args.kwargs
    assert call["bot_id"] == f"{expected_bot}:{expected_owner}"
    assert call["metadata"]["sender_options"] == {"from": expected_owner}
    assert saved.owner == PrincipalRef("human", "creator")
    bots.list_matches_by_current_owner.assert_any_call("worker-b", "wrong-owner")


@pytest.mark.asyncio
@pytest.mark.parametrize("qualified", [False, True])
async def test_cross_owner_route_survives_restart_messages_observation_and_optimize(
    business, replanning_configs, monkeypatch, qualified
):
    candidate = "worker-b:other-owner" if qualified else "worker-b"
    bot = FakeBot()
    injector, _, stages = assemble(
        business, replanning_configs, ["worker-a", candidate], bot=bot
    )
    choose = Mock(side_effect=lambda pool: pool[-1])
    monkeypatch.setattr(rollout_engine, "choice", choose)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("cross-owner", stages)
        collet = await service.create_product_collet(profile.id, "build it")
        before = injector.get(RolloutRepository).get_collet(collet.id)
        route = before.records[0].route
        assert route.owner_id == "other-owner"
        # A new composition root reads the committed route, not the Collet owner.
        restarted, _, _ = assemble(business, replanning_configs, [candidate], bot=bot)
        repository = restarted.get(RolloutRepository)
        restored = repository.get_collet(collet.id)
        assert restored.records[0].route == route
        new_service = restarted.get(ProductProfileServiceProtocol)
        await new_service.query_stage_rollout_details(
            before.current().stages[0].stage_rollout_id
        )
        assert (
            bot.get_session_messages.await_args.kwargs["bot_id"]
            == "worker-b:other-owner"
        )
        await restarted.get(RolloutEngine).advance(collet.id, business.owner)
        assert (
            bot.get_session_runtime_status.await_args.kwargs["bot_id"]
            == "worker-b:other-owner"
        )
        await restarted.get(RolloutEngine).report_internal(
            ProgressEvent(
                E.RUN_FAILED,
                before.current().stages[0].stage_rollout_id,
                [],
                [],
                "failed",
            ),
            "cross-owner-failure",
        )
        # A different random result must not switch an OPTIMIZE continuation.
        choose.side_effect = lambda pool: pool[0]
        await new_service.interactive(
            before.current_rollout_id, "continue-other-owner", "please fix it"
        )
        after = repository.get_collet(collet.id)
        continued = after.records[-1].route
        assert continued.bot_id == route.bot_id
        assert continued.owner_id == route.owner_id
        assert continued.session_id == route.session_id
        assert continued.run_id != route.run_id
        assert after.owner == before.owner
    assert bot.send_message.await_count - len(bot.planning_requests) == 2
    call = bot.send_message.await_args.kwargs
    assert call["metadata"]["session_id"] == route.session_id
    assert call["metadata"]["sender_options"] == {"from": "other-owner"}
    assert choose.call_args.args[0] == [AgentRef("bot", candidate)]

    with business.db.orm_session() as session:
        events = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .all()
        )
        assert len(events) == 2
        assert all(
            json.loads(event.payload)["route"]["owner_id"] == "other-owner"
            for event in events
        )
    with actor_context_scope(business.owner):
        corrupted = repository.get_collet(collet.id)
        corrupted.records[-1].route = replace(continued, owner_id="creator")
        with pytest.raises(Conflict, match="runtime route"):
            repository.save(corrupted, corrupted.revision)
        assert repository.get_collet(collet.id).records[-1].route == continued


@pytest.mark.asyncio
async def test_no_valid_candidates_never_calls_choice_or_provider(
    business, replanning_configs, monkeypatch
):
    injector, _, stages = assemble(
        business, replanning_configs, ["missing", "worker-b:wrong-owner"]
    )
    choose = Mock()
    monkeypatch.setattr(rollout_engine, "choice", choose)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("invalid", stages)
        with pytest.raises(Invalid, match="no valid Bot execution candidate"):
            await service.create_product_collet(profile.id, "build it")
    choose.assert_not_called()
    injector.get(OpenApiBotDeliveryPort).send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_candidate_database_failures_are_not_silently_filtered(
    business, replanning_configs, monkeypatch
):
    injector, bots, stages = assemble(
        business, replanning_configs, ["worker-a", "worker-b"]
    )
    original = bots.classify_forum_recipient.side_effect

    def lookup(bot_id):
        if bot_id == "worker-b":
            raise RuntimeError("database unavailable")
        return original(bot_id)

    bots.classify_forum_recipient.side_effect = lookup
    choose = Mock()
    monkeypatch.setattr(rollout_engine, "choice", choose)
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("database-error", stages)
        with pytest.raises(RuntimeError, match="database unavailable"):
            await service.create_product_collet(profile.id, "build it")
    choose.assert_not_called()
    injector.get(OpenApiBotDeliveryPort).send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "corruption",
    [
        "missing-route",
        "missing-run",
        "null-route",
        "missing-owner",
        "empty-owner",
        "wrong-bot",
        "wrong-session",
        "wrong-run",
        "wrong-provider",
    ],
)
async def test_new_dispatch_audit_requires_complete_actual_route(
    business, replanning_configs, corruption
):
    injector, _, stages = assemble(business, replanning_configs, ["worker-b"])
    service = injector.get(ProductProfileServiceProtocol)
    with actor_context_scope(business.owner):
        profile = await service.create_product_profile("route-validation", stages)
        collet = await service.create_product_collet(profile.id, "build it")
    with business.db.orm_session() as session:
        audit = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
        )
        payload = json.loads(audit.payload)
        assert payload["schema"] == "product-runtime-stage-audit@2"
        if corruption == "missing-route":
            del payload["route"]
        elif corruption == "missing-run":
            del payload["run_id"]
        elif corruption == "null-route":
            payload["route"] = None
        elif corruption == "missing-owner":
            del payload["route"]["owner_id"]
        else:
            field, value = {
                "empty-owner": ("owner_id", ""),
                "wrong-bot": ("bot_id", "worker-a"),
                "wrong-session": ("session_id", "wrong-session"),
                "wrong-run": ("run_id", "wrong-run"),
                "wrong-provider": ("provider", "unconfigured-provider"),
            }[corruption]
            payload["route"][field] = value
        audit.payload = json.dumps(payload)
        frozen = audit.payload
    with actor_context_scope(business.owner), pytest.raises(Invalid):
        injector.get(RolloutRepository).get_collet(collet.id)
    with business.db.orm_session() as session:
        assert (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
            .payload
            == frozen
        )
