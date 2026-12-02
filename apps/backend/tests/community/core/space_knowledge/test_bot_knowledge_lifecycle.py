"""Real source/queue transactions, plus the deliberately unavailable consumer."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, select

from agentclaw.community.adapters.knowledge_platform.bot_authorization_lifecycle import (
    UnavailableBotKnowledgeTransitionExecutor,
)
from agentclaw.community.core.base import Base
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository as BotRepositoryProtocol,
)
from agentclaw.community.core.repository.implementations.bot.knowledge_effects import (
    NoBotKnowledgePersistenceEffects,
    QueuedBotKnowledgePersistenceEffects,
)
from agentclaw.community.core.space_knowledge.bot_authorization_tasks import (
    BotKnowledgeLifecycleTaskHandler,
)
from agentclaw.community.core.spaces.repository.models import SpaceModel
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.core.task_queue.types import Complete, Fail, Retry
from agentclaw.community.core.ports.bot_knowledge_lifecycle import (
    TASK_TYPE,
    BotKnowledgeChangeKind,
    BotKnowledgeSubject,
    BotKnowledgeTransition,
)
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.plugins.community.sqlite_database import (
    CommunitySqliteDatabase,
)
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)

APP = "lifecycle-test"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "dev")
    database = CommunitySqliteDatabase(
        f"sqlite:///{tmp_path / 'facts.db'}", create_schema=False
    )
    Base.metadata.create_all(
        database._engine,
        tables=[BotModel.__table__, SpaceModel.__table__, TaskQueueModel.__table__],
    )
    with database.orm_session() as session:
        for pk in (1, 2):
            session.add(
                SpaceModel(
                    id=pk,
                    space_code=f"space-{pk}",
                    space_type="TEAM",
                    name="Team",
                    env="dev",
                    created_by="001",
                    updated_by="001",
                )
            )
    yield (
        database,
        BotRepository(database, QueuedBotKnowledgePersistenceEffects(app=APP)),
    )
    database._engine.dispose()


def create(bots, *, bot_id="0007", **updates):
    return bots.insert(
        {
            "bot_id": bot_id,
            "entity_id": "0001",
            "entity_type": "staff",
            "owner_id": "0001",
            "creator_id": "0001",
            "space_id": 1,
            "env": "dev",
            **updates,
        }
    )


def changes(database):
    with database.orm_session() as session:
        rows = session.scalars(select(TaskQueueModel).order_by(TaskQueueModel.id)).all()
        return [
            BotKnowledgeTransition.from_payload(row.to_record().payload) for row in rows
        ]


def test_create_move_return_delete_preserves_each_fact_and_opaque_identity(store):
    database, bots = store
    with avernet_tenant_scope("tenant-case-sensitive"):
        bot = create(bots)
        bots.update_space_by_owner(bot_id="0007", owner_id="0001", space_id=2)
        bots.update_space_by_owner(bot_id="0007", owner_id="0001", space_id=1)
        assert bots.soft_delete_by_owner("0007", "0001")
        assert not bots.soft_delete_by_owner("0007", "0001")
    events = changes(database)
    assert [e.kind for e in events] == [
        BotKnowledgeChangeKind.ENTER,
        BotKnowledgeChangeKind.MOVE,
        BotKnowledgeChangeKind.MOVE,
        BotKnowledgeChangeKind.EXIT,
    ]
    assert [
        (e.before.space_id if e.before else None, e.after.space_id if e.after else None)
        for e in events
    ] == [(None, 1), (1, 2), (2, 1), (1, None)]
    assert all(
        e.bot_pk == bot["id"] and e.avernet_tenant == "tenant-case-sensitive"
        for e in events
    )
    assert all(e.app == APP and e.environment == "dev" for e in events)
    assert len({e.operation_id for e in events}) == len(events)
    assert all("source_task_id" not in e.to_payload() for e in events)
    assert events[0].after.bot_id == "0007" and events[0].after.owner_id == "0001"


def test_unrelated_state_and_same_space_do_not_emit(store):
    database, bots = store
    create(bots)
    first = changes(database)
    bots.update_space_by_owner(bot_id="0007", owner_id="0001", space_id=1)
    for state in ("ACTIVE", "STOPPED", "PENDING"):
        bots.update_by_owner("0007", "0001", {"status": state, "bot_name": "Renamed"})
    bots.update_by_owner("0007", "0001", {"ext": {"ordinary": True}})
    assert changes(database) == first


def test_both_create_paths_and_null_space_are_captured_verbatim(store):
    database, bots = store
    create(bots, space_id=None)
    bots.insert_with_initial_skill_layout(
        {
            "bot_id": "second",
            "entity_id": "0001",
            "entity_type": "staff",
            "owner_id": "0001",
            "creator_id": "0001",
            "space_id": 1,
            "env": "dev",
        },
        layout=None,
    )
    events = changes(database)
    assert len(events) == 2
    assert events[0].after.space_id is None
    assert events[1].after.space_id == 1


@pytest.mark.parametrize("operation", ["create", "create_layout", "move", "delete"])
def test_queue_insert_failure_rolls_back_source_write(store, operation):
    database, bots = store
    if operation not in {"create", "create_layout"}:
        create(bots)
    before = changes(database)

    def fail_queue(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO AC_TASK_QUEUE"):
            raise RuntimeError("injected queue failure")

    event.listen(database._engine, "before_cursor_execute", fail_queue)
    try:
        with pytest.raises(RuntimeError, match="injected queue failure"):
            if operation == "create":
                create(bots)
            elif operation == "create_layout":
                bots.insert_with_initial_skill_layout(
                    {
                        "bot_id": "0007",
                        "entity_id": "0001",
                        "entity_type": "staff",
                        "owner_id": "0001",
                        "creator_id": "0001",
                        "space_id": 1,
                        "env": "dev",
                    },
                    layout=None,
                )
            elif operation == "move":
                bots.update_space_by_owner(bot_id="0007", owner_id="0001", space_id=2)
            else:
                bots.soft_delete_by_owner("0007", "0001")
    finally:
        event.remove(database._engine, "before_cursor_execute", fail_queue)
    assert changes(database) == before
    source = bots.get_by_id_and_owner("0007", "0001")
    if operation in {"create", "create_layout"}:
        assert source is None
    else:
        assert source["space_id"] == 1


def test_source_commit_failure_rolls_back_flushed_queue_and_bot(store):
    database, bots = store

    def fail_commit(connection):
        raise RuntimeError("injected commit failure")

    event.listen(database._engine, "commit", fail_commit)
    try:
        with pytest.raises(RuntimeError, match="injected commit failure"):
            create(bots)
    finally:
        event.remove(database._engine, "commit", fail_commit)
    assert changes(database) == []
    assert bots.get_by_id_and_owner("0007", "0001") is None


def test_disabled_capture_needs_no_queue_table(store):
    database, _ = store
    TaskQueueModel.__table__.drop(database._engine)
    bots = BotRepository(database, NoBotKnowledgePersistenceEffects())
    create(bots)
    bots.update_space_by_owner(bot_id="0007", owner_id="0001", space_id=2)
    assert bots.soft_delete_by_owner("0007", "0001")


def test_explicit_environment_is_preserved_and_other_tenant_cannot_capture(
    store, monkeypatch
):
    database, bots = store
    with database.orm_session() as session:
        session.add(
            SpaceModel(
                id=3,
                space_code="space-pre",
                space_type="TEAM",
                name="Pre",
                env="pre",
                created_by="0001",
                updated_by="0001",
            )
        )
    monkeypatch.setenv("SERVER_ENV", "pre")
    create(bots, space_id=3)
    monkeypatch.setenv("SERVER_ENV", "dev")
    with avernet_tenant_scope("not-the-owner-tenant"):
        assert (
            bots.update_space_by_owner(
                bot_id="0007", owner_id="0001", space_id=3, env="pre"
            )
            is None
        )
    assert len(changes(database)) == 1
    assert changes(database)[0].environment == "pre"


def sample_change():
    return BotKnowledgeTransition(
        operation_id="operation-1",
        bot_pk=7,
        environment="dev",
        app=APP,
        avernet_tenant="source-tenant",
        before=None,
        after=BotKnowledgeSubject("0007", "0001", "0001", 1),
    )


def test_handler_delivers_classified_transition_and_restores_tenant():
    seen = []

    class Executor:
        def apply(self, change):
            seen.append((change, get_current_avernet_tenant()))

    handler = BotKnowledgeLifecycleTaskHandler(Executor(), environment="dev", app=APP)
    with avernet_tenant_scope("caller-tenant"):
        assert isinstance(handler.handle(sample_change().to_payload()), Complete)
        assert get_current_avernet_tenant() == "caller-tenant"
    assert seen == [(sample_change(), "source-tenant")]


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", True),
        ("version", 99),
        ("bot_pk", True),
        ("avernet_tenant", ""),
        ("operation_id", ""),
        ("before", {}),
    ],
)
def test_handler_rejects_malformed_messages_without_execution(field, value):
    executor = Mock()
    handler = BotKnowledgeLifecycleTaskHandler(executor, environment="dev", app=APP)
    raw = sample_change().to_payload()
    raw[field] = value
    assert isinstance(handler.handle(raw), Fail)
    executor.apply.assert_not_called()


@pytest.mark.parametrize("field,value", [("environment", "pre"), ("app", "other-app")])
def test_handler_rejects_other_deployment_scope(field, value):
    executor = Mock()
    handler = BotKnowledgeLifecycleTaskHandler(executor, environment="dev", app=APP)
    raw = sample_change().to_payload()
    raw[field] = value
    assert isinstance(handler.handle(raw), Fail)
    executor.apply.assert_not_called()


def test_unavailable_and_partial_execution_retry_instead_of_claiming_success():
    handler = BotKnowledgeLifecycleTaskHandler(
        UnavailableBotKnowledgeTransitionExecutor(),
        environment="dev",
        app=APP,
    )
    assert isinstance(handler.handle(sample_change().to_payload()), Retry)
    executor = Mock()
    executor.apply.side_effect = RuntimeError("sensitive upstream error")
    handler = BotKnowledgeLifecycleTaskHandler(executor, environment="dev", app=APP)
    outcome = handler.handle(sample_change().to_payload())
    assert isinstance(outcome, Retry)
    assert "sensitive" not in outcome.error


def test_same_space_owner_handoff_is_not_reentry_and_parser_rejects_noop():
    change = sample_change()
    old = change.after
    new = replace(old, owner_id="0002")
    change = replace(change, before=old, after=new)
    assert (
        BotKnowledgeTransition.from_payload(change.to_payload()).kind
        == BotKnowledgeChangeKind.OWNER_HANDOFF
    )
    with pytest.raises(ValueError, match="no change"):
        BotKnowledgeTransition.from_payload(replace(change, after=old).to_payload())


@pytest.mark.asyncio
async def test_full_di_source_worker_executor_chain_is_off_loop(store, monkeypatch):
    import asyncio
    import threading
    from injector import Module
    from agentclaw.community.core.config.sofa import sofa_config
    from agentclaw.community.core.ports.bot_knowledge_authorization import (
        BotKnowledgeTransitionExecutor,
    )
    from agentclaw.community.core.repository.protocols.bot_knowledge_effects import (
        BotKnowledgePersistenceEffects,
    )
    from agentclaw.community.core.space_knowledge.bot_authorization_tasks import (
        BotKnowledgeLifecycleRegistration,
    )
    from agentclaw.community.core.task_queue.services.worker import TaskWorker
    from agentclaw.community.core.task_queue.types import TaskStatus
    from agentclaw.community.di import DeployProfile, build_injector
    from agentclaw.community.di.config import TaskQueueConfig, TaskQueueWorkerConfig
    from agentclaw.community.kernel.lifecycle import discover_lifecycle_participants
    from agentclaw.community.plugin_api.database import DatabasePlugin

    database, _ = store
    entered, release = threading.Event(), threading.Event()
    calls = []
    loop_thread = threading.get_ident()

    class RecordingExecutor(BotKnowledgeTransitionExecutor):
        def apply(self, change):
            calls.append((change, threading.get_ident(), get_current_avernet_tenant()))
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test did not release executor")

    recording = RecordingExecutor()

    class Boundaries(Module):
        def configure(self, binder):
            binder.bind(DatabasePlugin, to=database)
            binder.bind(BotKnowledgeTransitionExecutor, to=recording)
            binder.bind(TaskQueueConfig, to=TaskQueueConfig(app=APP))
            binder.bind(
                TaskQueueWorkerConfig,
                to=TaskQueueWorkerConfig(
                    enabled=True,
                    poll_interval_seconds=0.02,
                    poll_jitter_seconds=0,
                    batch_size=1,
                    max_concurrency=1,
                ),
            )

    monkeypatch.setitem(
        vars(sofa_config),
        "user_config",
        {
            "bot_knowledge_lifecycle": {"capture_enabled": True},
        },
    )
    graph = build_injector(profile=DeployProfile.TEST, extra_modules=[Boundaries()])
    assert isinstance(
        graph.get(BotKnowledgePersistenceEffects), QueuedBotKnowledgePersistenceEffects
    )
    registration = graph.get(BotKnowledgeLifecycleRegistration)
    assert registration in discover_lifecycle_participants(graph)
    await registration.bootstrap()
    with avernet_tenant_scope("worker-source-tenant"):
        create(graph.get(BotRepositoryProtocol))
    assert calls == []  # source writes must never execute authorization
    worker = graph.get(TaskWorker)
    await worker.startup()
    try:
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 3), timeout=4)
        # This ready callback must run while the synchronous executor is held.
        heartbeat = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(heartbeat.set_result, True)
        assert await asyncio.wait_for(heartbeat, timeout=1)
        release.set()

        def succeeded():
            with database.orm_session() as session:
                row = session.scalars(
                    select(TaskQueueModel).where(TaskQueueModel.task_type == TASK_TYPE)
                ).one()
                return row.status == TaskStatus.SUCCEEDED.value

        for _ in range(150):
            if await asyncio.to_thread(succeeded):
                break
            await asyncio.sleep(0.02)
        assert await asyncio.to_thread(succeeded)
        change, thread_id, tenant = calls[0]
        assert change.kind == BotKnowledgeChangeKind.ENTER
        assert thread_id != loop_thread
        assert tenant == "worker-source-tenant"
        assert len(calls) == 1
    finally:
        release.set()
        await worker.shutdown()


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {"capture_enabled": "true"},
        {"unknown": True},
        {"capture_enabled": True, "unexpected": True},
    ],
)
def test_explicit_malformed_capture_fails_boot(store, monkeypatch, raw):
    from injector import Module
    from agentclaw.community.core.config.sofa import sofa_config
    from agentclaw.community.di import DeployProfile, build_injector
    from agentclaw.community.plugin_api.database import DatabasePlugin

    database, _ = store
    TaskQueueModel.__table__.drop(database._engine)
    monkeypatch.setitem(
        vars(sofa_config), "user_config", {"bot_knowledge_lifecycle": raw}
    )

    class Boundary(Module):
        def configure(self, binder):
            binder.bind(DatabasePlugin, to=database)

    with pytest.raises(ValueError, match="bot_knowledge_lifecycle"):
        build_injector(profile=DeployProfile.TEST, extra_modules=[Boundary()])


@pytest.mark.parametrize(
    "block", [{}, {"bot_knowledge_lifecycle": {"capture_enabled": False}}]
)
def test_disabled_business_di_needs_no_queue_table(store, monkeypatch, block):
    from injector import Module
    from agentclaw.community.core.config.sofa import sofa_config
    from agentclaw.community.core.repository.protocols.bot_knowledge_effects import (
        BotKnowledgePersistenceEffects,
    )
    from agentclaw.community.di import DeployProfile, build_injector
    from agentclaw.community.plugin_api.database import DatabasePlugin

    database, _ = store
    TaskQueueModel.__table__.drop(database._engine)
    monkeypatch.setitem(vars(sofa_config), "user_config", block)

    class Boundary(Module):
        def configure(self, binder):
            binder.bind(DatabasePlugin, to=database)

    graph = build_injector(profile=DeployProfile.TEST, extra_modules=[Boundary()])
    assert isinstance(
        graph.get(BotKnowledgePersistenceEffects), NoBotKnowledgePersistenceEffects
    )
    create(graph.get(BotRepositoryProtocol))


def test_business_di_capture_failure_rolls_back_source(store, monkeypatch):
    from injector import Module
    from agentclaw.community.core.config.sofa import sofa_config
    from agentclaw.community.di import DeployProfile, build_injector
    from agentclaw.community.plugin_api.database import DatabasePlugin

    database, _ = store
    monkeypatch.setitem(
        vars(sofa_config),
        "user_config",
        {
            "bot_knowledge_lifecycle": {"capture_enabled": True},
        },
    )

    class Boundary(Module):
        def configure(self, binder):
            binder.bind(DatabasePlugin, to=database)

    graph = build_injector(profile=DeployProfile.TEST, extra_modules=[Boundary()])

    def fail_queue_write(
        connection, cursor, statement, parameters, context, executemany
    ):
        if statement.startswith("INSERT INTO ac_task_queue"):
            raise RuntimeError("injected queue failure")

    event.listen(database._engine, "before_cursor_execute", fail_queue_write)
    try:
        with pytest.raises(RuntimeError, match="injected queue failure"):
            create(graph.get(BotRepositoryProtocol))
        with database.orm_session() as session:
            assert session.query(BotModel).count() == 0
            assert session.query(TaskQueueModel).count() == 0
    finally:
        event.remove(database._engine, "before_cursor_execute", fail_queue_write)


@pytest.mark.parametrize("size", [1, 15, 100])
def test_capture_sql_growth_is_constant_per_change_and_status_updates_add_no_queue_io(
    store, size
):
    database, bots = store
    queue_statements = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        if "ac_task_queue" in statement.lower():
            queue_statements.append(statement.lstrip().split()[0].upper())

    event.listen(database._engine, "before_cursor_execute", observe)
    try:
        for number in range(size):
            create(bots, bot_id=f"bot-{number}")
        assert queue_statements.count("INSERT") == size
        assert queue_statements.count("UPDATE") == 0
        assert queue_statements.count("SELECT") == 0
        queue_statements.clear()
        for number in range(size):
            bots.update_by_owner(f"bot-{number}", "0001", {"status": "ACTIVE"})
        assert queue_statements == []
    finally:
        event.remove(database._engine, "before_cursor_execute", observe)
