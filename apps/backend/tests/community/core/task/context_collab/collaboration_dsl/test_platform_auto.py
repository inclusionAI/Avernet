"""Deferred Todo decisions use real scoped SQL and the installed DSL engine."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.mode_prediction import (
    parse_prediction,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
)
from .fixtures import inline, install_candidate_hook, TEST_BINDING


def prediction(template="relay_central", parameters=None):
    return {
        "schema": "context-collab/mode-prediction@1",
        "template_id": template,
        "parameters": parameters or {},
    }


async def setup_auto(h, predictor):
    install_candidate_hook(h)
    service = PlatformAutoService(h.dsl, predictor)
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
        ProductProfileService,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
        OwnerProductRuntimeAuthorization,
    )

    h.facade = ProductProfileService(
        SimpleNamespace(),
        OwnerProductRuntimeAuthorization(),
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        candidate_skills=SimpleNamespace(notify=AsyncMock()),
        collaboration_runtime=h.dsl,
        platform_auto=service,
    )
    profile = await h.facade.create_product_profile(
        "todo-auto",
        "",
        collaboration=inline('swarm(planner="agent",stage_mode="single")'),
    )
    return service, profile


@pytest.mark.asyncio
async def test_creation_returns_before_prediction_and_replay_keeps_identity(runtime):
    started, release = asyncio.Event(), asyncio.Event()

    async def predict(content, actor):
        started.set()
        await release.wait()
        return prediction("relay_distributed")

    predictor = SimpleNamespace(predict=predict)
    auto, profile = await setup_auto(runtime, predictor)
    try:
        options = CollaborationOptions(request_id="todo-1")
        collet = await asyncio.wait_for(
            runtime.facade.create_product_collet(
                profile.id,
                "objective",
                mode="platform_auto",
                candidate_scope_binding=TEST_BINDING,
                collaboration=options,
            ),
            2,
        )
        await started.wait()
        assert collet.status == "PENDING_MODE"
        replay = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
            collaboration=options,
        )
        assert replay.id == collet.id
        assert await runtime.facade.query_collet_rollout(collet.id) == []
        release.set()
        await auto.drain()
        state = runtime.storage.read(collet.id, runtime.actor)
        assert (
            state.snapshot["definition"]["collaboration"]["template_id"]
            == "relay_distributed"
        )
        assert len(state.rollouts) == 1
        assert runtime.host.calls
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template,parameters",
    [
        ("relay_central", {"max_rollout_num": 1}),
        ("relay_distributed", {}),
        (
            "open_discuss",
            {"discussion_mode": "single", "min_participants": 1, "max_participants": 2},
        ),
    ],
)
async def test_three_predictions_activate_same_collet(runtime, template, parameters):
    auto, profile = await setup_auto(
        runtime,
        SimpleNamespace(
            predict=AsyncMock(return_value=prediction(template, parameters))
        ),
    )
    try:
        collet = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
        )
        await auto.drain()
        state = runtime.storage.read(collet.id, runtime.actor)
        assert state.snapshot["definition"]["collaboration"]["template_id"] == template
        with runtime.storage.transaction() as session:
            assert session.query(ColletRow).count() == 1
            assert session.query(ColletRolloutRow).count() == len(state.rollouts)
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_prediction_failure_falls_back_and_admission_failure_is_recoverable(
    runtime,
):
    predictor = SimpleNamespace(
        predict=AsyncMock(side_effect=ValueError("invalid response"))
    )
    auto, profile = await setup_auto(runtime, predictor)
    runtime.host.fail = "require"
    try:
        collet = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
        )
        await auto.drain()
        assert await runtime.facade.query_collet_rollout(collet.id) == []
        runtime.host.fail = None
        await auto.recover_due(datetime.now(timezone.utc) + timedelta(minutes=6), 10)
        await auto.drain()
        assert (
            runtime.storage.read(collet.id, runtime.actor).snapshot["definition"][
                "collaboration"
            ]["template_id"]
            == "relay_central"
        )
        predictor.predict.assert_awaited_once()
    finally:
        await auto.shutdown()


@pytest.mark.parametrize(
    "value",
    [
        prediction("workflow"),
        prediction("open_discuss"),
        prediction(parameters={"initial_rollout_num": 1}),
        {**prediction(), "dsl": "single()"},
        prediction(parameters={"max_rollout_num": True}),
    ],
)
def test_prediction_rejects_invalid_mode_or_parameters(value):
    with pytest.raises(ValueError):
        parse_prediction(value)


@pytest.mark.asyncio
async def test_harness_strict_five_minutes_recovers_process_loss(runtime):
    predictor = SimpleNamespace(
        predict=AsyncMock(return_value=prediction("relay_distributed"))
    )
    auto, profile = await setup_auto(runtime, predictor)
    identity, _ = auto.repository.create(
        profile.id, "objective", runtime.actor, "crashed-before-schedule", TEST_BINDING
    )
    with runtime.storage.transaction() as session:
        row = session.get(ColletRow, identity)
        created = datetime.fromisoformat(
            json.loads(row.execution_snapshot)["created_at"]
        )
    # Recovery comes from a different process/service instance after a committed create.
    restarted = PlatformAutoService(runtime.dsl, predictor)
    try:
        await restarted.recover_due(created + timedelta(minutes=5), 10)
        await restarted.drain()
        predictor.predict.assert_not_awaited()
        await restarted.recover_due(created + timedelta(minutes=5, microseconds=1), 10)
        await restarted.drain()
        predictor.predict.assert_awaited_once()
        assert runtime.storage.read(identity, runtime.actor).rollouts
    finally:
        await restarted.shutdown()
        await auto.shutdown()


@pytest.mark.asyncio
async def test_concurrent_recovery_claims_and_late_reply_fence(runtime):
    auto, profile = await setup_auto(runtime, SimpleNamespace(predict=AsyncMock()))
    identity, _ = auto.repository.create(
        profile.id, "objective", runtime.actor, "lease-race", TEST_BINDING
    )
    now = datetime.now(timezone.utc) + timedelta(minutes=6)
    first, second = await asyncio.gather(
        asyncio.to_thread(auto.repository.claim, identity, now, recovery=True),
        asyncio.to_thread(auto.repository.claim, identity, now, recovery=True),
    )
    assert (first is None) != (second is None)
    winner = first or second
    newer = auto.repository.claim(identity, now + timedelta(seconds=241), recovery=True)
    assert newer is not None
    assert not auto.repository.decide(
        identity, winner[2]["fence"], prediction(), runtime.actor, ""
    )
    assert auto.repository.decide(
        identity, newer[2]["fence"], prediction("relay_distributed"), runtime.actor, ""
    )
    await auto.shutdown()


@pytest.mark.asyncio
async def test_pending_recovery_and_reads_are_scope_isolated(runtime):
    from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

    predictor = SimpleNamespace(predict=AsyncMock(return_value=prediction()))
    auto, profile = await setup_auto(runtime, predictor)
    identity, _ = auto.repository.create(
        profile.id, "objective", runtime.actor, "scope", TEST_BINDING
    )
    with avernet_tenant_scope("other-tenant"):
        assert not await auto.is_pending(identity)
        assert (
            await auto.recover_due(
                datetime.now(timezone.utc) + timedelta(minutes=6), 10
            )
            == 0
        )
        await auto.drain()
    predictor.predict.assert_not_awaited()
    await auto.shutdown()


@pytest.mark.asyncio
async def test_replay_after_activation_keeps_one_collet_and_conflicting_content_rejected(
    runtime,
):
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabVersionConflict,
    )

    predictor = SimpleNamespace(
        predict=AsyncMock(return_value=prediction("relay_distributed"))
    )
    auto, profile = await setup_auto(runtime, predictor)
    try:
        options = CollaborationOptions(request_id="stable")
        collet = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
            collaboration=options,
        )
        await auto.drain()
        replay = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
            collaboration=options,
        )
        await auto.drain()
        assert replay.id == collet.id
        predictor.predict.assert_awaited_once()
        with pytest.raises(ContextCollabVersionConflict):
            await runtime.facade.create_product_collet(
                profile.id,
                "different",
                mode="platform_auto",
                candidate_scope_binding=TEST_BINDING,
                collaboration=options,
            )
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {"template_id": "workflow"},
        prediction(parameters={"max_rollout_num": 0}),
        "not JSON",
    ],
)
async def test_invalid_bot_advice_uses_central_fallback(runtime, bad):
    auto, profile = await setup_auto(
        runtime, SimpleNamespace(predict=AsyncMock(return_value=bad))
    )
    try:
        collet = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
        )
        await auto.drain()
        state = runtime.storage.read(collet.id, runtime.actor)
        assert (
            state.snapshot["definition"]["collaboration"]["template_id"]
            == "relay_central"
        )
        assert len(state.rollouts) == 5
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_runtime_authorization_denial_prevents_assistant_io(runtime):
    from agentclaw.community.core.errors import Forbidden

    predictor = SimpleNamespace(predict=AsyncMock(return_value=prediction()))
    auto, profile = await setup_auto(runtime, predictor)
    identity, _ = auto.repository.create(
        profile.id, "objective", runtime.actor, "revoked", TEST_BINDING
    )
    runtime.storage.authorization = Mock()
    runtime.storage.authorization.check.side_effect = Forbidden("runtime access denied")
    try:
        await auto.recover_due(datetime.now(timezone.utc) + timedelta(minutes=6), 10)
        await auto.drain()
        predictor.predict.assert_not_awaited()
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_todo_creation_scheduler_handoff_progress_and_completion(runtime):
    from unittest.mock import Mock
    from agentclaw.community.core.repository.implementations.task.todos.models import (
        TodoModel,
        TodoSourceBindingModel,
        TodoStageInstanceModel,
    )
    from agentclaw.community.core.repository.implementations.task.todos.todo_repository import (
        TodoRepository,
    )
    from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.task.todos.collaboration.protocol import (
        TodoCollaborationPort,
    )
    from agentclaw.community.core.task.todos.execution_protocol import (
        TodoExecutionServiceProtocol,
    )
    from agentclaw.community.core.task.todos.bot_team_service_protocol import (
        TodoBotTeamServiceProtocol,
    )
    from agentclaw.community.core.task.todos.template_creation_protocol import (
        TodoTemplateCreationServiceProtocol,
    )
    from agentclaw.community.core.task.todos.services.todo_service import TodoService
    from agentclaw.community.core.task.todos.services.todo_product_creation_service import (
        TodoProductCreationService,
    )
    from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
        TodoProductProgressService,
    )
    from agentclaw.community.core.task.todos.product_state_sync_service import (
        TodoProductStateSyncService,
    )
    from agentclaw.community.core.task.todos.models import TodoMode, TodoStatus
    from agentclaw.community.core.task.todos.product_creation_models import (
        TodoOwnerInput,
    )
    from agentclaw.community.core.task.todos.notification_models import (
        TodoNotificationPublishResult,
        TodoNotificationPublishStatus,
    )
    from agentclaw.community.core.base import Base
    from .fixtures import finish

    Base.metadata.create_all(
        runtime.engine,
        tables=[
            m.__table__
            for m in (TodoModel, TodoSourceBindingModel, TodoStageInstanceModel)
        ],
    )
    transaction = runtime.storage.db.transactional_orm_session
    repository = TodoRepository(
        SimpleNamespace(orm_session=transaction, transactional_orm_session=transaction)
    )
    access = Mock(spec=SpaceAccessServiceProtocol)
    access.require_space_member.return_value = (Mock(), Mock())
    todos = TodoService(
        repository,
        access,
        Mock(spec=BotRepository),
        Mock(spec=TodoCollaborationPort),
        Mock(spec=TodoExecutionServiceProtocol),
    )
    bots = Mock(spec=TodoBotTeamServiceProtocol)
    predictor = SimpleNamespace(
        predict=AsyncMock(
            return_value=prediction(
                "open_discuss",
                {
                    "discussion_mode": "single",
                    "min_participants": 1,
                    "max_participants": 1,
                },
            )
        )
    )
    auto, _ = await setup_auto(runtime, predictor)
    from agentclaw.community.core.task.todos.candidate_scope import (
        TodoCandidateScopeHook,
        TODO_CANDIDATE_HOOK,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        CandidateScopePolicy,
    )
    from agentclaw.community.core.repository.implementations.bot.bot import (
        BotRepository as SqlBots,
    )
    from agentclaw.community.plugin_api.models import BotModel
    from agentclaw.community.core.spaces.models import SpaceType

    Base.metadata.create_all(runtime.engine, tables=[BotModel.__table__])
    with runtime.storage.transaction(write=True) as session:
        session.add(
            BotModel(
                bot_id="bot-a",
                entity_id="bot-a",
                entity_type="bot",
                creator_id="creator",
                owner_id="creator",
                space_id=7,
                status="ACTIVE",
            )
        )
    hook_access = Mock(spec=SpaceAccessServiceProtocol)
    hook_access.require_space_member.return_value = (
        SimpleNamespace(id=7, space_type=SpaceType.TEAM),
        Mock(),
    )
    policy = CandidateScopePolicy(
        {
            TODO_CANDIDATE_HOOK: TodoCandidateScopeHook(
                repository, SqlBots(runtime.storage.db), hook_access
            )
        }
    )
    runtime.dsl.candidate_scopes = runtime.dsl.worker.candidate_scopes = policy
    creation = TodoProductCreationService(
        todos,
        bots,
        Mock(spec=TodoTemplateCreationServiceProtocol),
        runtime.facade,
        repository,
    )
    try:
        todo = creation.create_todo(
            space_id=7,
            actor_id="creator",
            title="delegate",
            description="objective",
            mode=TodoMode.PLATFORM_AUTO,
            owner=TodoOwnerInput("creator", "Creator"),
        )
        assert todo.product_collet_id is None
        bound, other = await asyncio.gather(
            creation.start_product_todo(todo_id=todo.todo_id, actor_id="creator"),
            creation.start_product_todo(todo_id=todo.todo_id, actor_id="other-member"),
        )
        assert bound.product_collet_id is not None
        assert other.product_collet_id == bound.product_collet_id
        assert bound.status is TodoStatus.IN_PROGRESS
        again = await creation.ensure_product_collet(
            todo_id=todo.todo_id, actor_id="creator"
        )
        assert again.todo.product_collet_id == bound.product_collet_id
        await auto.drain()
        predictor.predict.assert_awaited_once()
        assert predictor.predict.call_args.args[1].actor.principal_id == "creator"
        with runtime.storage.transaction() as session:
            assert session.query(ColletRow).count() == 1
        progress = await TodoProductProgressService(
            todos, bots, runtime.facade, Mock()
        ).get_progress(todo_id=todo.todo_id, actor_id="creator")
        assert not progress.runtime_unavailable
        assert progress.stages
        assert progress.stages[0].stage_rollout_id
        from agentclaw.community.core.task.todos.progress_projection_service import (
            TodoProgressProjectionService,
        )
        from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
            TodoProgressProjectionRepositoryProtocol,
        )
        from agentclaw.community.core.task.todos.progress_summary import (
            TodoProgressLLMProtocol,
        )

        projection = Mock(spec=TodoProgressProjectionRepositoryProtocol)
        summarizer = Mock(spec=TodoProgressLLMProtocol)
        summary_result, failures = await TodoProgressProjectionService(
            repository, runtime.facade, projection, summarizer
        ).execute_once(now=datetime.now(timezone.utc), batch_size=10, message_limit=20)
        assert summary_result == {"inspected": 1, "updated": 0, "failed": 0}
        assert not failures
        assert not projection.mock_calls
        assert not summarizer.mock_calls
        await finish(runtime, SimpleNamespace(id=bound.product_collet_id))
        notifications = Mock()
        notifications.publish.return_value = TodoNotificationPublishResult(
            TodoNotificationPublishStatus.PUBLISHED
        )
        sync = TodoProductStateSyncService(
            todos=repository,
            product_profiles=runtime.facade,
            notifications=notifications,
            bot_teams=bots,
            interactions=Mock(),
        )
        result = await sync.sync_todo(todo=bound, now=datetime.now(timezone.utc))
        assert result.transitioned
        assert repository.get_todo(todo_id=todo.todo_id).status is TodoStatus.COMPLETED
        assert notifications.publish.call_args.args[0].todo_id == todo.todo_id
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_prediction_timeout_falls_back_without_blocking_creation(
    runtime, monkeypatch
):
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime import (
        platform_auto,
    )

    monkeypatch.setattr(platform_auto, "_PREDICTION_TIMEOUT", 0.02)
    cancelled = asyncio.Event()

    async def slow_predict(content, actor):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    auto, profile = await setup_auto(runtime, SimpleNamespace(predict=slow_predict))
    try:
        collet = await runtime.facade.create_product_collet(
            profile.id,
            "objective",
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
        )
        assert collet.status == "PENDING_MODE"
        await auto.drain()
        assert cancelled.is_set()
        state = runtime.storage.read(collet.id, runtime.actor)
        assert state.snapshot["platform_auto"]["selection"] == prediction()
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_shutdown_leaves_lease_recoverable_on_restart(runtime):
    started = asyncio.Event()

    async def predict(content, actor):
        started.set()
        await asyncio.Event().wait()

    auto, profile = await setup_auto(runtime, SimpleNamespace(predict=predict))
    collet = await runtime.facade.create_product_collet(
        profile.id,
        "objective",
        mode="platform_auto",
        candidate_scope_binding=TEST_BINDING,
    )
    await started.wait()
    await auto.shutdown()
    predictor = SimpleNamespace(predict=AsyncMock(return_value=prediction()))
    restarted = PlatformAutoService(runtime.dsl, predictor)
    try:
        await restarted.recover_due(
            datetime.now(timezone.utc) + timedelta(minutes=6), 10
        )
        await restarted.drain()
        predictor.predict.assert_awaited_once()
        assert runtime.storage.read(collet.id, runtime.actor).rollouts
    finally:
        await restarted.shutdown()


@pytest.mark.asyncio
async def test_dsl_pump_pages_past_long_running_collets_and_isolates_errors(runtime):
    from unittest.mock import patch
    from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
    from agentclaw.community.utils.env_utils import get_current_env

    predictor = SimpleNamespace(predict=AsyncMock(return_value=prediction()))
    auto, profile = await setup_auto(runtime, predictor)
    try:
        collets = []
        for i in range(5):
            collets.append(
                await runtime.facade.create_product_collet(
                    profile.id,
                    f"objective {i}",
                    mode="platform_auto",
                    candidate_scope_binding=TEST_BINDING,
                )
            )
            # Each background activation must reach the DSL engine before the next
            # Collet is created. This keeps the fixture's ID pages independent of
            # scheduling or server timing instead of racing five activation tasks.
            await auto.drain()
            assert not await auto.is_pending(collets[-1].id)
        identities = sorted(c.id for c in collets)
        driven = []

        async def record_drive(identity, actor, limit):
            driven.append(identity)
            assert actor.actor.principal_type == "system"
            assert actor.actor.principal_id == "collaboration-dsl-worker"
            if identity == identities[0]:
                raise RuntimeError("one broken task must not starve other tasks")

        scope = (get_current_avernet_tenant(), get_current_env())
        with patch.object(runtime.dsl.worker, "drive", side_effect=record_drive):
            for _ in range(3):
                await auto.recover_due(datetime.now(timezone.utc), 2)
                await auto.drain()
            assert driven == identities
            # A short last page wraps, rather than keeping the last page forever.
            await auto.recover_due(datetime.now(timezone.utc), 2)
            await auto.drain()
            assert driven == identities + identities[:2]
            assert auto._pump_after_ids[scope] == identities[1]
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_g2_tick_schedules_recovery_without_waiting_for_slow_assistant(runtime):
    from unittest.mock import Mock
    from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
        ColletHarness,
    )
    from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
        ColletHarnessRepository,
    )

    started, release = asyncio.Event(), asyncio.Event()

    async def predict(content, actor):
        started.set()
        await release.wait()
        return prediction()

    auto, profile = await setup_auto(runtime, SimpleNamespace(predict=predict))
    identity, _ = auto.repository.create(
        profile.id, "objective", runtime.actor, "lost-before-launch", TEST_BINDING
    )
    legacy = Mock(spec=ColletHarnessRepository)
    legacy.scan.return_value = []
    harness = ColletHarness(
        legacy,
        runtime.facade,
        None,
        mode_recovery=auto,
        clock=lambda: datetime.now(timezone.utc) + timedelta(minutes=6),
    )
    try:
        result = await asyncio.wait_for(harness.run_once(), timeout=2)
        assert result["errors"] == 0
        legacy.scan.assert_called_once()
        await asyncio.wait_for(started.wait(), timeout=2)
        release.set()
        await auto.drain()
        assert runtime.storage.read(identity, runtime.actor).rollouts
    finally:
        release.set()
        await auto.shutdown()


@pytest.mark.asyncio
async def test_resolve_stops_pending_activation_when_todo_is_cancelled(runtime):
    auto, profile = await setup_auto(
        runtime,
        SimpleNamespace(predict=AsyncMock(return_value=prediction("relay_central"))),
    )
    try:
        from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
            CandidateScopePolicy,
        )
        from agentclaw.community.core.task.todos.candidate_scope import (
            TodoCandidateScopeHook,
        )
        from agentclaw.community.core.task.todos.models import TodoStatus

        class _CancelledTodos:
            def get_todo(self, *, todo_id):
                return SimpleNamespace(status=TodoStatus.CANCELLED)

        policy = CandidateScopePolicy(
            {
                TEST_BINDING.hook: TodoCandidateScopeHook(
                    _CancelledTodos(), Mock(), Mock()
                )
            }
        )
        runtime.dsl.candidate_scopes = runtime.dsl.worker.candidate_scopes = policy
        identity, status = auto.repository.create(
            profile.id,
            "objective",
            runtime.actor,
            "cancelled-before-activation",
            TEST_BINDING,
        )
        assert status == "PENDING_MODE"

        await auto.resolve(identity)

        with runtime.storage.transaction() as session:
            row = session.query(ColletRow).filter_by(id=identity).one()
            assert row.status == "CANCELLED"
        assert await runtime.facade.query_collet_rollout(identity) == []
        assert runtime.host.calls == []
        assert auto.repository.scan(0, 10, datetime.now(timezone.utc)) == []
    finally:
        await auto.shutdown()
