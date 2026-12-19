"""Platform delegation persists and activates the same Collet without a Profile."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScopeBinding,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    EventRow,
    ProductProfileRow,
)
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from .fixtures import TEST_BINDING, install_candidate_hook, inline


def decision(mode="CollabModeHandOff", parameters=None):
    return {
        "schema": "context-collab/mode-prediction@2",
        "mode": mode,
        "parameters": parameters or {},
    }


@asynccontextmanager
async def delegated(h, predictor):
    install_candidate_hook(h)
    auto = PlatformAutoService(h.dsl, predictor)
    h.facade._platform_auto = auto
    try:
        yield auto
    finally:
        await auto.shutdown()


def counts(h):
    with h.storage.transaction() as session:
        return tuple(
            h.storage.query(session, model).count()
            for model in (ProductProfileRow, ColletRow)
        )


async def create(h, content="objective", request_id="stable"):
    return await h.facade.create_product_collet(
        None,
        content,
        mode="platform_auto",
        candidate_scope_binding=TEST_BINDING,
        collaboration=CollaborationOptions(request_id=request_id),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,parameters,width",
    [
        ("CollabModeReact", {}, 5),  # Deferred prediction keeps its existing defaults.
        ("CollabModeReact", {"max_rollout_num": 2}, 2),
        ("CollabModeHandOff", {}, 1),
        (
            "CollabModeOpen",
            {"discussion_mode": "single", "min_participants": 1, "max_participants": 2},
            1,
        ),
    ],
)
async def test_predictions_activate_same_profile_free_collet(
    runtime, mode, parameters, width
):
    predictor = SimpleNamespace(
        predict=AsyncMock(return_value=decision(mode, parameters))
    )
    async with delegated(runtime, predictor) as auto:
        collet = await create(runtime)
        assert collet.status == "PENDING_MODE"
        assert collet.product_profile_id is None
        assert counts(runtime) == (0, 1)
        await auto.drain()
        state = runtime.storage.read(collet.id, runtime.actor)
        assert state.snapshot["definition"]["product_key"] == "todo"
        assert state.snapshot["definition"]["collaboration"]["mode"] == mode
        assert state.snapshot["candidate_scope_binding"] == TEST_BINDING.to_dict()
        assert state.snapshot["base_profile_id"] is None
        assert state.snapshot["base_profile_schema"] is None
        assert state.snapshot["base_profile_digest"] is None
        assert len(state.heads()) == width
        assert counts(runtime) == (0, 1)
        predictor.predict.assert_awaited_once()
        assert runtime.host.calls
        assert all(
            payload["candidate_scope"] == runtime.candidate_hook.scope.to_dict()
            for kind, _, payload, _ in runtime.host.calls
            if kind in {"plan", "recruit", "select", "dispatch"}
        )
        runtime.facade._candidate_skills.notify.assert_not_awaited()
        replay = await create(runtime)
        await auto.drain()
        assert replay.id == collet.id
        assert replay.product_profile_id is None
        assert replay.execution_engine == "collaboration_dsl_v1"
        predictor.predict.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_creation_and_replay_do_not_wait_for_prediction(runtime):
    started, release = asyncio.Event(), asyncio.Event()

    async def predict(content, actor):
        assert actor.actor == runtime.actor.actor
        assert counts(runtime) == (0, 1)  # Commit precedes external Bot IO.
        started.set()
        await release.wait()
        return decision()

    async with delegated(runtime, SimpleNamespace(predict=predict)) as auto:
        try:
            collet = await asyncio.wait_for(create(runtime), 2)
            await asyncio.wait_for(started.wait(), 2)
            replay = await create(runtime)
            assert replay.id == collet.id
            pending = await runtime.facade.query_collet_rollout(collet.id)
            assert pending == [] and pending.current_rollout_id is None
            assert not runtime.host.calls
            assert counts(runtime) == (0, 1)
            release.set()
            await auto.drain()
            assert runtime.storage.read(collet.id, runtime.actor).rollouts
        finally:
            release.set()


@pytest.mark.asyncio
async def test_fallback_and_failed_admission_recover_without_profile_or_reprediction(
    runtime,
):
    predictor = SimpleNamespace(predict=AsyncMock(side_effect=ValueError("bad advice")))
    async with delegated(runtime, predictor) as auto:
        runtime.host.fail = "require"
        collet = await create(runtime)
        await auto.drain()
        assert counts(runtime) == (0, 1)
        assert await auto.is_pending(collet.id)
        runtime.host.fail = None
        await auto.recover_due(datetime.now(timezone.utc) + timedelta(minutes=6), 10)
        await auto.drain()
        state = runtime.storage.read(collet.id, runtime.actor)
        assert (
            state.snapshot["definition"]["collaboration"]["mode"] == "CollabModeReact"
        )
        assert state.snapshot["platform_auto"]["selection"] == decision(
            "CollabModeReact"
        )
        assert state.snapshot["candidate_scope_binding"] == TEST_BINDING.to_dict()
        assert counts(runtime) == (0, 1)
        predictor.predict.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_loss_and_strict_five_minute_recovery_need_no_profile(runtime):
    install_candidate_hook(runtime)
    creator = PlatformAutoService(runtime.dsl, SimpleNamespace(predict=AsyncMock()))
    identity, _ = creator.repository.create(
        None, "goal", runtime.actor, "lost", TEST_BINDING
    )
    await creator.shutdown()
    with runtime.storage.transaction() as session:
        pending = json.loads(session.get(ColletRow, identity).execution_snapshot)
    created = datetime.fromisoformat(pending["created_at"])
    predictor = SimpleNamespace(predict=AsyncMock(return_value=decision()))
    async with delegated(runtime, predictor) as restarted:
        await restarted.recover_due(created + timedelta(minutes=5), 10)
        await restarted.drain()
        predictor.predict.assert_not_awaited()
        await restarted.recover_due(created + timedelta(minutes=5, microseconds=1), 10)
        await restarted.drain()
        predictor.predict.assert_awaited_once()
        assert runtime.storage.read(identity, runtime.actor).rollouts
        assert counts(runtime) == (0, 1)


@pytest.mark.asyncio
async def test_profile_free_concurrent_creates_and_conflicts(runtime):
    install_candidate_hook(runtime)
    auto = PlatformAutoService(runtime.dsl, SimpleNamespace(predict=AsyncMock()))
    try:
        results = await asyncio.gather(
            *(
                asyncio.to_thread(
                    auto.repository.create,
                    None,
                    "goal",
                    runtime.actor,
                    "same",
                    TEST_BINDING,
                )
                for _ in range(4)
            )
        )
        assert len({identity for identity, _ in results}) == 1
        assert counts(runtime) == (0, 1)
        for content, binding in [
            ("changed goal", TEST_BINDING),
            ("goal", CandidateScopeBinding(TEST_BINDING.hook, "changed-reference")),
        ]:
            with pytest.raises(Conflict):
                auto.repository.create(None, content, runtime.actor, "same", binding)
        with avernet_tenant_scope("other-tenant"):
            other, _ = auto.repository.create(
                None, "goal", runtime.actor, "same", TEST_BINDING
            )
            assert other != results[0][0]
            assert not await auto.is_pending(results[0][0])
        with actor_context_scope(ActorContext(PrincipalRef("human", "other"), "test")):
            other, _ = auto.repository.create(
                None, "goal", current_actor_context(), "same", TEST_BINDING
            )
            assert other != results[0][0]
        assert counts(runtime) == (0, 2)  # Only this tenant's rows.
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_profile_free_recovery_retains_fences_and_revalidates_candidate_scope(
    runtime,
):
    predictor = SimpleNamespace(predict=AsyncMock(return_value=decision()))
    async with delegated(runtime, predictor) as auto:
        identity, _ = auto.repository.create(
            None, "goal", runtime.actor, "fenced", TEST_BINDING
        )
        now = datetime.now(timezone.utc) + timedelta(minutes=6)
        first = auto.repository.claim(identity, now, recovery=True)
        newer = auto.repository.claim(
            identity, now + timedelta(seconds=241), recovery=True
        )
        assert first and newer
        assert not auto.repository.decide(
            identity, first[2]["fence"], decision(), runtime.actor, ""
        )
        runtime.candidate_hook.error = Forbidden("Space access revoked")
        # Reset only the lease through the repository's public failure operation.
        auto.repository.failed(identity, newer[2]["fence"], runtime.actor, "restart")
        await auto.recover_due(now + timedelta(seconds=242), 10)
        await auto.drain()
        predictor.predict.assert_not_awaited()
        assert not runtime.host.calls
        assert await auto.is_pending(identity)
        runtime.candidate_hook.error = None
        await auto.recover_due(now + timedelta(seconds=243), 10)
        await auto.drain()
        assert runtime.storage.read(identity, runtime.actor).rollouts
        predictor.predict.assert_awaited_once()
        assert counts(runtime) == (0, 1)


@pytest.mark.asyncio
async def test_profile_free_auto_rejects_missing_hooks_and_runtime_authorization(
    runtime,
):
    with pytest.raises(Invalid, match="candidate scope binding"):
        await runtime.facade.create_product_collet(None, "goal", mode="platform_auto")
    with pytest.raises(Invalid, match="runtime is not installed"):
        await create(runtime)
    predictor = SimpleNamespace(predict=AsyncMock(return_value=decision()))
    async with delegated(runtime, predictor):
        denied = Mock(spec=ProductRuntimeAuthorization)
        denied.check.side_effect = Forbidden("denied")
        with (
            patch.object(runtime.storage, "authorization", denied),
            pytest.raises(Forbidden),
        ):
            await create(runtime)
        predictor.predict.assert_not_awaited()
        assert counts(runtime) == (0, 0)


@pytest.mark.asyncio
async def test_profile_free_auto_still_rejects_caller_dsl_or_bindings(runtime):
    async with delegated(runtime, SimpleNamespace(predict=AsyncMock())):
        for options in [
            inline('single(candidates=["bot-a"])'),
            CollaborationOptions(bindings={}),
        ]:
            with pytest.raises(Invalid, match="only accepts"):
                await runtime.facade.create_product_collet(
                    None,
                    "goal",
                    mode="platform_auto",
                    collaboration=options,
                    candidate_scope_binding=TEST_BINDING,
                )
        assert counts(runtime) == (0, 0)


@pytest.mark.asyncio
async def test_unrelated_integrity_failure_rolls_back_and_is_not_hidden(runtime):
    auto = PlatformAutoService(runtime.dsl, SimpleNamespace(predict=AsyncMock()))

    def fail_insert(*_):
        raise IntegrityError("event insert failed", {}, RuntimeError("storage error"))

    event.listen(EventRow, "before_insert", fail_insert)
    try:
        with pytest.raises(IntegrityError):
            auto.repository.create(
                None, "goal", runtime.actor, "failed-write", TEST_BINDING
            )
        assert counts(runtime) == (0, 0)
    finally:
        event.remove(EventRow, "before_insert", fail_insert)
        await auto.shutdown()


@pytest.mark.asyncio
async def test_no_request_id_keeps_independent_profile_free_invocations(runtime):
    predictor = SimpleNamespace(predict=AsyncMock(return_value=decision()))
    async with delegated(runtime, predictor) as auto:
        ids = []
        for _ in range(2):
            collet = await runtime.facade.create_product_collet(
                None, "goal", mode="platform_auto", candidate_scope_binding=TEST_BINDING
            )
            ids.append(collet.id)
            await auto.drain()
        assert len(set(ids)) == 2
        assert counts(runtime) == (0, 2)
        assert predictor.predict.await_count == 2
