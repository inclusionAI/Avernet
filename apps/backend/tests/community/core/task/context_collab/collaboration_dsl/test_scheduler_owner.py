"""Live application handover against one shared config and durable DSL store."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from injector import Injector

from agentclaw.community.core.config.provider import load_config
from agentclaw.community.core.task.context_collab.collaboration import CollaborationHost
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.task_config import scheduler_owner
from agentclaw.community.core.task.task_config.orm import TaskConfigModel
from agentclaw.community.core.task.task_config.repository import TaskConfigRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_config.scheduler_owner import (
    CONFIG_NAME,
    CollaborationSchedulerOwner,
)
from agentclaw.community.core.task.task_config.service import TaskConfigService
from agentclaw.community.di.modules.task.collaboration_dsl import CollaborationDslModule
from agentclaw.community.plugin_api.database import DatabasePlugin
from .fixtures import finish, options
from .test_goal_projection import case as case, create as create_goal
from .test_profile_free_platform_auto import create, decision, delegated


@pytest.fixture
def deployment(monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "prepub")

    def switch(app):
        monkeypatch.setattr(load_config(), "app_name", app)

    switch("agentclaw")
    return switch


@pytest.fixture
def shared(deployment, runtime):
    h = runtime
    TaskConfigModel.__table__.create(h.engine)
    configs = TaskConfigRepository(h.storage.db)
    injector = scheduler(h, configs)
    h.worker = injector.get(CollaborationWorker)
    h.owner = injector.get(CollaborationSchedulerOwner)
    h.configs = configs

    def assign(app, env="pre"):
        TaskConfigService(configs).set_config(
            config_name=CONFIG_NAME,
            env=env,
            config_type="single_string",
            config_value=app,
        )

    h.assign = assign
    return h


def scheduler(h, configs):
    injector = Injector([CollaborationDslModule()], auto_bind=False)
    for port, value in (
        (DatabasePlugin, h.storage.db),
        (ProductRuntimeAuthorization, h.storage.authorization),
        (CollaborationHost, h.host),
        (TaskConfigRepositoryProtocol, configs),
    ):
        injector.binder.bind(port, to=value)
    return injector


def test_live_owner_default_pre_switch_rollback_and_production_guard(
    shared, deployment, monkeypatch
):
    h = shared
    assert h.owner.allowed()
    deployment("unrelated")
    assert not h.owner.allowed()
    deployment("agentclawengine")
    assert not h.owner.allowed()
    h.assign("agentclawengine")
    assert h.owner.allowed()
    deployment("agentclaw")
    assert not h.owner.allowed()
    monkeypatch.setenv("SERVER_ENV", "gray")
    assert h.owner.allowed()  # No prod record; pre is independent.
    h.assign("agentclawengine", env="prod")
    assert h.owner.allowed()
    deployment("agentclawengine")
    assert not h.owner.allowed()
    monkeypatch.setenv("SERVER_ENV", "pre")
    assert h.owner.allowed()
    h.assign("agentclaw")
    assert not h.owner.allowed()
    deployment("agentclaw")
    assert h.owner.allowed()


@pytest.mark.parametrize(
    "kind,value",
    [
        ("bool", '"agentclawengine"'),
        ("single_string", ""),
        ("single_string", '""'),
        ("single_string", "agentclawengine"),
        ("single_string", '"agentclawengine "'),
        ("single_string", '"AGENTCLAWENGINE"'),
        ("single_string", "agentclaw"),
        ("single_string", '"other"'),
        ("single_string", "null"),
        ("single_string", '"agentclaw "'),
    ],
)
def test_invalid_or_empty_values_use_agentclaw(shared, deployment, kind, value):
    h = shared
    h.configs.upsert(
        config_name=CONFIG_NAME, env="pre", config_type=kind, config_value=value
    )
    for app in ("agentclaw", "agentclawengine"):
        deployment(app)
        assert h.owner.allowed() is (app == "agentclaw")
        with h.storage.transaction(write=True) as session:
            assert h.owner.allowed(session) is (app == "agentclaw")


def test_read_failure_uses_default_but_unknown_identity_cannot_claim(
    shared, deployment
):
    h = shared
    broken = Mock()
    broken.get_by_name.side_effect = RuntimeError("read failed")
    broken.query.side_effect = RuntimeError("claim read failed")
    for app in ("agentclaw", "agentclawengine", ""):
        deployment(app)
        assert CollaborationSchedulerOwner(None).allowed() is (app == "agentclaw")
        assert CollaborationSchedulerOwner(broken).allowed() is (app == "agentclaw")
        assert h.owner.allowed(broken) is (app == "agentclaw")


async def handoff(h):
    return await h.facade.create_product_collet(
        None, "goal", collaboration=options("relay_distributed", {"max_rollout_num": 1})
    )


@pytest.mark.asyncio
async def test_switch_during_recruitment_keeps_result_but_next_claim_moves(
    shared, deployment, monkeypatch
):
    h = shared

    @contextmanager
    def commit_on_normal_exit():
        with h.storage.db.factory() as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    monkeypatch.setattr(
        h.storage.db, "transactional_orm_session", commit_on_normal_exit
    )
    deployment("agentclawengine")
    collet = await handoff(h)
    assert await h.facade.query_collet_rollout(collet.id, False)
    assert await h.worker.run_once() == 0
    assert await h.worker.drive(collet.id, h.actor) == 0
    assert not h.host.calls
    deployment("agentclaw")
    original = h.host.execute

    async def switch_during_io(kind, *args):
        if kind == "recruit":
            h.assign("agentclawengine")
        return await original(kind, *args)

    h.host.execute = switch_during_io
    committed = []
    h.worker.store.on_commit = committed.append
    assert await h.worker.drive(collet.id, h.actor) == 1
    assert committed == [collet.id, collet.id]
    assert [call[0] for call in h.host.calls] == ["recruit"]
    # Rejected follow-up must not leave an unowned SENDING row or publish
    # an uncommitted revision to the product listener.
    snapshot = h.storage.read(collet.id, h.actor)
    assert all(d["status"] != "SENDING" for d in snapshot.dispatches.values())
    deployment("agentclawengine")
    assert await h.worker.run_once() == 1
    assert [call[0] for call in h.host.calls] == ["recruit", "dispatch"]
    assert h.storage.read(collet.id, h.actor).dispatches
    h.assign("agentclaw")
    deployment("agentclaw")
    assert await h.worker.run_once() == 0
    assert len(h.host.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["recruit", "dispatch", "cancel"])
async def test_unknown_is_only_reconciled_by_new_owner(shared, deployment, failure):
    h = shared
    collet = await handoff(h)
    if failure == "cancel":
        await h.worker.drive(collet.id, h.actor)
        root = h.storage.read(collet.id, h.actor).heads()[0]["id"]
        await h.facade.interactive(root, "stop", '{"kind":"stop"}')
    h.host.fail = failure
    with pytest.raises(RuntimeError, match="provider outcome unknown"):
        await h.worker.drive(collet.id, h.actor)
    calls = list(h.host.calls)
    h.host.fail = None
    h.assign("agentclawengine")
    await h.worker.recover_unknown(collet.id, h.actor, 10)
    assert h.host.calls == calls
    deployment("agentclawengine")
    assert await h.worker.drive(collet.id, h.actor) == 0
    assert [call[:2] for call in h.host.calls[len(calls) :]] == [
        ("reconcile", calls[-1][1])
    ]


@pytest.mark.asyncio
async def test_non_owner_deferred_prediction_remains_pending_until_owner_recovery(
    shared, deployment
):
    h = shared
    h.dsl.worker = h.worker
    h.dsl.storage = h.worker.store
    predictor = SimpleNamespace(predict=AsyncMock(return_value=decision()))
    deployment("agentclawengine")
    async with delegated(h, predictor) as auto:
        collet = await create(h)
        await auto.drain()
        assert await auto.is_pending(collet.id)
        predictor.predict.assert_not_awaited()
        h.assign("agentclawengine")
        now = datetime.now(timezone.utc)
        await auto.recover_due(now, 10)
        await auto.drain()
        predictor.predict.assert_not_awaited()
        await auto.recover_due(now + timedelta(minutes=6), 10)
        await auto.drain()
        predictor.predict.assert_awaited_once()
        assert not await auto.is_pending(collet.id)
        assert h.host.calls


@pytest.mark.asyncio
async def test_other_scheduler_does_not_take_product_graph_or_wake(
    shared, case, deployment
):
    h = case
    h.worker.candidate_scopes = h.dsl.candidate_scopes
    h.assign("agentclawengine")
    collet = await create_goal(h)
    assert await h.worker.run_once() == 0
    deployment("agentclawengine")
    await h.worker.run_once()
    await finish(
        h,
        collet,
        event="propose_finish",
        body={"evidence_refs": ["a" * 32]},
        request="finish",
    )
    await finish(h, collet, request="final")
    await h.worker.run_once()
    assert not h.sync.due()
    await h.sync.sync(collet.id)
    h.bot.send_message.assert_not_awaited()
    deployment("agentclaw")
    assert h.sync.due() == [collet.id]
    await h.sync.sync(collet.id)
    assert len(h.tasks.get_task_dashboard("goal-1").tasks) == 2
    h.bot.send_message.assert_awaited_once()
    assert h.bot.send_message.await_args.kwargs["metadata"]["session_id"] == "source"
    assert not h.sync.due()


@pytest.mark.asyncio
async def test_two_live_schedulers_handover_and_revert_same_collet(shared, monkeypatch):
    """Two independent loops, cursors and workers; only the database is authoritative."""
    from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
        ColletHarness,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
        PlatformAutoService,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
        DslProductRuntime,
    )

    h = shared
    collet = await handoff(h)
    app = ContextVar("test_scheduler_app")
    monkeypatch.setattr(scheduler_owner, "get_current_executor_app", app.get)
    started, release = asyncio.Event(), asyncio.Event()
    effects = []
    original = h.host.execute

    async def execute(kind, *args):
        effects.append((app.get("report-endpoint"), kind))
        if kind == "recruit":
            started.set()
            await release.wait()
        return await original(kind, *args)

    h.host.execute = execute

    def instance(name):
        injector = scheduler(h, TaskConfigRepository(h.storage.db))
        runtime = injector.get(DslProductRuntime)
        recovery = PlatformAutoService(runtime, None)
        # No legacy Product Collets in this database. Use the real DSL pump.
        harness = ColletHarness(
            Mock(scan=Mock(return_value=[])), h.facade, None, mode_recovery=recovery
        )
        harness.can_schedule = injector.get(CollaborationSchedulerOwner).allowed

        async def tick():
            token = app.set(name)
            try:
                await harness.run_once()
                await recovery.drain()
            finally:
                app.reset(token)

        return tick

    old, new = instance("agentclaw"), instance("agentclawengine")
    in_flight = asyncio.create_task(old())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        h.assign("agentclawengine")
        await new()  # A live SENDING operation is not another recruit request.
        assert effects == [("agentclaw", "recruit")]
    finally:
        release.set()
        await in_flight
    assert effects == [("agentclaw", "recruit")]
    await asyncio.gather(old(), new())
    assert effects == [("agentclaw", "recruit"), ("agentclawengine", "dispatch")]
    await finish(
        h,
        collet,
        event="propose_next",
        body={
            "mode": "single",
            "participants": ["bot-b"],
            "objective": "continue",
            "acceptance": ["tested"],
        },
        request="next",
    )
    await finish(h, collet, request="first")
    h.assign("agentclaw")
    await asyncio.gather(new(), old())
    assert effects[2:] == [("report-endpoint", "verify"), ("agentclaw", "dispatch")]
    assert len(h.storage.read(collet.id, h.actor).stages) == 2


@pytest.mark.asyncio
async def test_scan_fallback_cannot_override_successful_claim_read(shared, monkeypatch):
    h = shared
    collet = await handoff(h)
    h.assign("agentclawengine")
    monkeypatch.setattr(
        h.configs, "get_by_name", Mock(side_effect=RuntimeError("offline"))
    )
    assert h.owner.allowed()
    assert await h.worker.drive(collet.id, h.actor) == 0
    assert not h.host.calls


@pytest.mark.asyncio
async def test_missing_config_table_defaults_to_agentclaw_on_both_checks(
    shared, deployment
):
    h = shared
    collet = await handoff(h)
    TaskConfigModel.__table__.drop(h.engine)
    deployment("agentclawengine")
    assert await h.worker.run_once() == 0
    deployment("agentclaw")
    assert await h.worker.drive(collet.id, h.actor) == 2
    assert [call[0] for call in h.host.calls] == ["recruit", "dispatch"]


@pytest.mark.asyncio
async def test_one_sided_read_failure_can_admit_both_but_not_repeat_same_work(
    shared, monkeypatch
):
    """Fallback is local to a reader; reservations, not config, fence each operation."""
    from sqlalchemy import event

    h = shared
    collet = await handoff(h)
    h.assign("agentclawengine")
    engine = scheduler(h, TaskConfigRepository(h.storage.db)).get(CollaborationWorker)
    app = ContextVar("test_app", default="agentclaw")
    monkeypatch.setattr(scheduler_owner, "get_current_executor_app", app.get)

    def fail_old_reads(conn, cursor, statement, params, context, many):
        if app.get() == "agentclaw" and "FROM task_config" in statement:
            raise RuntimeError("one application cannot read configuration")

    event.listen(h.engine, "before_cursor_execute", fail_old_reads)
    try:
        # Even the in-transaction config lookup fails on the old deployment.
        assert await h.worker.drive(collet.id, h.actor, limit=1) == 1
        app.set("agentclawengine")
        assert await engine.run_once() == 1
        assert [call[0] for call in h.host.calls] == ["recruit", "dispatch"]
    finally:
        event.remove(h.engine, "before_cursor_execute", fail_old_reads)
