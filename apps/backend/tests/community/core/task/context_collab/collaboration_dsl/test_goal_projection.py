"""Real DSL, task persistence, Stage revisions and original-session delivery."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.core.base import Base
from agentclaw.community.core.repository.implementations.task.task_graph_repository import (
    TaskGraphRepository,
)
from agentclaw.community.core.repository.implementations.task.task_info_repository import (
    TaskInfoRepository,
)
from agentclaw.community.core.repository.implementations.task.task_node_run_info_repository import (
    TaskNodeRunInfoRepository,
)
from agentclaw.community.core.task.task_center.task_service import TaskService
from agentclaw.community.core.task.task_center.collab_sync import CollaborationSync
from agentclaw.community.core.task.task_center.collab_entry import (
    _create_registered,
    _register,
    _submission,
    _lookup,
)
from agentclaw.community.core.task.task_context.task_graph_service import (
    TaskGraphService,
)
from agentclaw.community.core.task.task_context.collab_projection import (
    advancement,
    project,
    REVIEW,
)
from agentclaw.community.core.task.repository.collet_binding import TaskColletBinding
from agentclaw.community.core.task.repository.models import (
    TaskInfoModel,
    TaskNodeModel,
    TaskNodeRelationModel,
    TaskNodeRunInfoModel,
    TaskArtifactModel,
)
from agentclaw.community.core.task.domain.errors import TaskStateError
from agentclaw.community.core.task.domain.requests import TaskInfoRequest
from agentclaw.community.core.task.domain.models import (
    TaskSpec,
    Goal,
    Context,
    AcceptanceCriteria,
    TaskSourceType,
    Status,
    TaskNodePatch,
    AcceptanceResult,
    AcceptanceVerdict,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScopeBinding,
)
from agentclaw.community.adapters.http.task import product_profiles
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from .fixtures import finish, options, CandidateHook


@pytest.fixture
def case(runtime):
    h = runtime
    Base.metadata.create_all(
        h.engine,
        tables=[
            m.__table__
            for m in (
                TaskInfoModel,
                TaskNodeModel,
                TaskNodeRelationModel,
                TaskNodeRunInfoModel,
                TaskColletBinding,
                TaskArtifactModel,
            )
        ],
    )
    db = h.storage.db
    h.repo = TaskGraphRepository(db)
    h.graph = TaskGraphService(h.repo)
    h.tasks = TaskService(
        h.graph,
        task_info_repo=TaskInfoRepository(db),
        task_node_run_info_repo=TaskNodeRunInfoRepository(db),
        task_id_provider=lambda: "goal-1",
    )
    h.bot = AsyncMock()
    h.sync = CollaborationSync(h.storage, h.tasks, h.facade, h.bot)
    h.entry = TaskInfoRequest(
        TaskSpec(Context(), Goal("original", [AcceptanceCriteria("1", "proof")])),
        TaskSourceType.BOT,
        "visitor",
        "entry:1",
        {"main_session_id": "source"},
    )
    h.binding = CandidateScopeBinding("initiator_bot_space_candidates", "entry:1")
    h.dsl.candidate_scopes.hooks[h.binding.hook] = CandidateHook()
    return h


def current(h, **extra):
    p = h.graph.query_task_dashboard("goal-1").extend_props
    return replace(
        h.entry,
        execution_config=dict(
            main_session_id="source",
            task_id="goal-1",
            collet_id=p["collet_id"],
            collet_revision=p["collet_revision"],
            **extra,
        ),
    )


async def submit(adapter, entry, products, content, opts, binding):
    registration = _submission(
        adapter.storage, entry, opts.request_id, binding.reference
    )
    await _register(adapter, registration)
    return await _create_registered(
        adapter, binding.reference, products, content, opts, binding
    )


async def create(h, entry=None, key="r1"):
    with actor_context_scope(product_actor()):
        return await submit(
            h.sync,
            entry or h.entry,
            h.facade,
            "remaining",
            options("relay_distributed", {"max_rollout_num": 1}, request_id=key),
            h.binding,
        )


def product_actor():
    from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
        ActorContext,
    )
    from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
        PrincipalRef,
    )

    return ActorContext(
        PrincipalRef("system", "product-runtime-ingress"), "product_create"
    )


@pytest.mark.asyncio
async def test_rounds_and_real_handoff(case):
    h = case
    c = await create(h)
    assert (await create(h)).id == c.id
    assert h.tasks.get_task_nodes_by_session("source")[0].task_id == "goal-1"
    assert not h.repo.list_recoverable()
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(
        h,
        c,
        event="propose_next",
        body=dict(
            mode="single",
            participants=["bot-b"],
            objective="next",
            acceptance=["tested"],
        ),
        request="next",
    )
    await finish(h, c, request="first")
    await h.dsl.worker.drive(c.id, h.actor)
    assert h.sync.due() == [c.id]
    await h.sync.sync(c.id)
    g = h.tasks.get_task_dashboard("goal-1")
    root, a, b = g.tasks
    assert root.task_spec.goal.objective == "original" and root.status == Status.RUNNING
    assert a.status == Status.SUCCESS and b.status == Status.RUNNING
    assert (a.node_id, b.node_id) in [(e.src_id, e.dst_id) for e in g.relations]
    assert (
        h.tasks.get_task_nodes_by_session(b.run_info.extend_props["session_id"])[
            0
        ].node_id
        == b.node_id
    )
    with pytest.raises(ContextCollabValidationError):
        await create(h, current(h), "premature")
    await finish(
        h,
        c,
        event="propose_finish",
        body={"evidence_refs": ["a" * 32]},
        request="finish",
    )
    await finish(h, c, request="end")
    await h.dsl.worker.drive(c.id, h.actor)
    await h.sync.sync(c.id)
    await h.sync.sync(c.id)
    h.bot.send_message.assert_awaited_once()
    assert h.bot.send_message.await_args.kwargs["metadata"]["session_id"] == "source"
    assert h.bot.send_message.await_args.kwargs["bot_id"] == "entry:1"
    assert not h.sync.due() and g.status == Status.RUNNING
    old = current(h)
    second = await create(h, old, "r2")
    assert second.id != c.id
    assert (await create(h, old, "r2")).id == second.id
    await h.sync.sync(c.id)
    g = h.tasks.get_task_dashboard("goal-1")
    assert g.extend_props["collet_id"] == second.id
    assert len(g.tasks) == 3 and g.loop_round == 1
    with pytest.raises(TaskStateError):
        h.sync.decide(
            old,
            TaskNodePatch(
                "goal-1", "goal-1", status=Status.HUNG, failure_reason="stale"
            ),
        )
    await h.dsl.worker.drive(second.id, h.actor)
    await finish(
        h,
        second,
        event="propose_finish",
        body={"evidence_refs": ["a" * 32]},
        request="finish2",
    )
    await finish(h, second, request="end2")
    await h.dsl.worker.drive(second.id, h.actor)
    await h.sync.sync(second.id)
    assert h.bot.send_message.await_count == 2
    h.sync.decide(
        current(h),
        TaskNodePatch(
            "goal-1",
            "goal-1",
            acceptance_result=AcceptanceResult(AcceptanceVerdict.DONE),
            output_patch={"final_conclusion": "verified"},
        ),
    )
    loaded = h.repo.load_graph("goal-1")
    assert (
        loaded.effective_status == Status.SUCCESS
        and loaded.output["final_conclusion"] == "verified"
    )
    assert len(loaded.tasks) == 4


@pytest.mark.asyncio
async def test_hitl_and_stage_replacement(case):
    h = case
    c = await create(h)
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c, event="report_blocked", body={"reason": "missing order id"})
    await h.sync.sync(c.id)
    g = h.graph.query_task_dashboard("goal-1")
    n = g.tasks[1]
    assert n.run_info.failure_reason == "missing order id"
    h.sync.decide(
        current(h),
        TaskNodePatch(
            "goal-1",
            "goal-1",
            status=Status.HUNG,
            failure_reason="waiting_for_user_input: order id",
        ),
    )
    assert g.status == n.status == Status.HUNG
    with pytest.raises(TaskStateError):
        h.sync.decide(
            current(h), TaskNodePatch("goal-1", "goal-1", status=Status.RUNNING)
        )
    h.sync.decide(
        current(h, user_replied=True),
        TaskNodePatch("goal-1", "goal-1", status=Status.RUNNING),
    )
    assert g.status == Status.RUNNING and "hung_reason" not in g.extend_props
    s = h.storage.read(c.id, h.actor)
    await h.dsl.interactive(
        s.heads()[0]["id"],
        "revise",
        '{"kind":"stage","stage_rollout_id":%d,"objective":"recheck"}'
        % s.stages[0]["id"],
    )
    await h.dsl.worker.drive(c.id, h.actor)
    await h.sync.sync(c.id)
    assert len(g.tasks) == 2 and g.tasks[1].node_id == n.node_id
    assert g.tasks[1].task_spec.goal.objective == "recheck"
    assert project(g, s, 1)[2] is False
    await h.sync.stop(current(h), "goal-1", "stop", "owner")
    assert h.storage.read(c.id, h.actor).collet["stopped"]
    assert h.repo.load_graph("goal-1").status == Status.CANCELLED


@pytest.mark.asyncio
async def test_projection_rules(case):
    h = case
    with pytest.raises(ContextCollabValidationError):
        await create(h, replace(h.entry, owner_bot_id="wrong:1"))
    c = await create(h)
    await h.dsl.worker.drive(c.id, h.actor)
    st = h.storage.read(c.id, h.actor)
    g = h.graph.query_task_dashboard("goal-1")
    st.collet["status"] = "BLOCKED"
    assert advancement(st).uncertain
    st.collet["status"] = "RUNNING"
    stage = st.stages[0]
    stage["status"] = "BLOCKED"
    assert not advancement(st).reason
    stage["status"] = "AWAITING_REVIEW"
    project(g, st, 1)
    assert g.status == Status.HUNG and g.extend_props["hung_reason"] == REVIEW
    st.stages.append(dict(stage, id=987, status="RUNNING"))
    assert not advancement(st).review
    st.stages.pop()
    st.collet["revision"] += 1
    stage["status"] = "SUCCEEDED"
    project(g, st, 1)
    assert g.status == Status.RUNNING and not g.extend_props.get("hung_reason")


@pytest.mark.asyncio
async def test_post_commit_listener(case):
    h = case
    await h.sync.startup()
    try:
        c = await create(h)
        await h.dsl.worker.drive(c.id, h.actor)
        await finish(h, c, event="report_blocked", body={"reason": "blocked"})
        async with asyncio.timeout(5):
            while not h.bot.send_message.await_count:
                await asyncio.sleep(0.02)
        assert h.repo.load_graph("goal-1").tasks[1].run_info.failure_reason == "blocked"
    finally:
        await h.sync.shutdown()


@pytest.mark.asyncio
async def test_manual_review_is_a_real_gate(case):
    h = case
    steps = [
        dict(
            name="a",
            objective="first",
            candidates=["bot-a"],
            depends_on=[],
            acceptance=["tested"],
            need_manual_review=True,
        ),
        dict(
            name="b",
            objective="second",
            candidates=["bot-b"],
            depends_on=["a"],
            acceptance=["tested"],
        ),
    ]
    opts = replace(
        options("workflow", {"max_rollout_num": 1}, "review"),
        bindings={"workflow": {"stages": steps}},
    )
    with actor_context_scope(product_actor()):
        c = await submit(h.sync, h.entry, h.facade, "workflow", opts, h.binding)
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c)
    await h.sync.sync(c.id)
    graph = h.graph.query_task_dashboard("goal-1")
    assert graph.status == Status.HUNG and graph.extend_props["hung_reason"] == REVIEW
    h.bot.send_message.assert_not_called()
    with pytest.raises(TaskStateError):
        h.sync.decide(
            current(h, user_replied=True),
            TaskNodePatch("goal-1", "goal-1", status=Status.RUNNING),
        )
    await h.facade.approve_stage_review(
        graph.tasks[1].run_info.extend_props["stage_rollout_id"], "yes"
    )
    await h.dsl.worker.drive(c.id, h.actor)
    await h.sync.sync(c.id)
    assert [n.status for n in graph.tasks] == [
        Status.RUNNING,
        Status.SUCCESS,
        Status.RUNNING,
    ]


@pytest.mark.asyncio
async def test_unregistered_handoff_remains_independent(case):
    from agentclaw.community.api.task.task_service import TaskServiceProtocol
    from agentclaw.community.adapters.http.task.router import router
    from .test_task_scenario_http import body, BASE
    from agentclaw.community.core.task.context_collab.collaboration import (
        CandidateScope,
    )

    h = case
    app = FastAPI()
    app.include_router(product_profiles.router)
    app.include_router(router)
    injector = Injector(auto_bind=False)
    for k, v in [
        (ProductProfileServiceProtocol, h.facade),
        (TaskServiceProtocol, h.tasks),
        (CollaborationSync, h.sync),
    ]:
        injector.binder.bind(k, to=v)
    attach_injector(app, injector)

    obj = body()
    hook = CandidateHook()
    hook.scope = CandidateScope("allowlist", ("a:1", "b:1"))
    hook.resolve_target = lambda ref, selector, scope: "b:1"
    h.dsl.candidate_scopes.hooks[obj["candidate_scope_hook"]] = hook
    with TestClient(app) as client:
        result = client.post(BASE + "/collets", json=obj)
        assert result.status_code == 200, result.text
        cid = result.json()["data"]["id"]
        assert client.post(BASE + "/collets", json=obj).json()["data"]["id"] == cid
        h.host.results["recruit"] = {"participants": ["b:1"]}
        await h.dsl.worker.drive(cid, product_actor())
        await finish(
            h,
            SimpleNamespace(id=cid),
            event="report_blocked",
            body={"reason": "need order id"},
        )
        await h.sync.sync(cid)
        assert not h.sync.due()
        assert h.tasks.get_task_nodes_by_session("source") == []
        with h.storage.transaction() as db:
            assert not db.query(TaskColletBinding).count()
            assert not db.query(TaskInfoModel).count()
        h.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_fencing_and_delivery_retry(case):
    h = case
    c = await create(h)
    with pytest.raises(TaskStateError):
        await h.tasks.stop_task("goal-1")
    with pytest.raises(TaskStateError):
        await h.tasks.update_task_node_info("goal-1", "goal-1", status="SUCCESS")
    with pytest.raises(ContextCollabValidationError):
        h.sync.decide(
            replace(current(h), owner_user_id="other"),
            TaskNodePatch("goal-1", "goal-1", status=Status.RUNNING),
        )
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c, event="report_blocked", body={"reason": "need order id"})
    h.bot.send_message.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        await h.sync.sync(c.id)
    key = h.bot.send_message.await_args.kwargs["message_id"]
    await h.sync.sync(c.id)
    assert h.bot.send_message.await_count == 1
    with h.storage.transaction(write=True) as db:
        db.query(TaskColletBinding).one().lease_until = 0
    h.bot.send_message.side_effect = None
    await asyncio.gather(h.sync.sync(c.id), h.sync.sync(c.id))
    assert h.bot.send_message.await_count == 2
    assert h.bot.send_message.await_args.kwargs["message_id"] == key
    with pytest.raises(TaskStateError):
        h.sync.decide(
            current(h),
            TaskNodePatch(
                "goal-1",
                "goal-1",
                acceptance_result=AcceptanceResult(AcceptanceVerdict.DONE),
            ),
        )


@pytest.mark.asyncio
async def test_transaction_rollback_and_restart(case, monkeypatch):
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRow,
    )
    from agentclaw.community.adapters.http.task.schemas import graph_to_dto

    h = case
    original = h.repo._insert_initial_graph

    def interrupted(*args):
        original(*args)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(h.repo, "_insert_initial_graph", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        await create(h)
    with h.storage.transaction() as db:
        assert all(
            db.query(model).count() == 0
            for model in (TaskInfoModel, TaskColletBinding, ColletRow, TaskNodeModel)
        )
    monkeypatch.setattr(h.repo, "_insert_initial_graph", original)
    c = await create(h)
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c, event="report_blocked", body={"reason": "missing user input"})
    h.tasks._graph = TaskGraphService(h.repo)
    sync = CollaborationSync(h.storage, h.tasks, h.facade, h.bot)
    assert sync.due() == [c.id]
    await sync.sync(c.id)
    h.graph = sync.graph
    sync.decide(
        current(h),
        TaskNodePatch(
            "goal-1",
            "goal-1",
            status=Status.HUNG,
            failure_reason="waiting_for_user_input",
        ),
    )
    dto = graph_to_dto(h.repo.load_graph("goal-1"))
    assert dto.status == "REVIEWING" and dto.tasks[1].status == "REVIEWING"
    assert dto.tasks[1].run_info.extend_props["session_id"]


@pytest.mark.asyncio
async def test_reservation_survives_separate_requests_and_restart(case, monkeypatch):
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRow,
    )
    from agentclaw.community.core.task.task_center.collab_entry import Submission

    h = case

    def unexpected():
        pytest.fail("registration must not dispatch the legacy engine")

    monkeypatch.setattr(h.tasks, "_wire_semantic_dispatcher", unexpected)
    pending = _submission(h.storage, h.entry, "retry", "entry:1")
    result = await _register(h.sync, pending)
    assert result.task_id == "goal-1" and result.node_id == result.task_id
    assert not h.sync.due()
    assert h.tasks.get_task_nodes_by_session("source")[0].task_id == result.task_id
    assert _lookup(h.storage, "unknown", "entry:1") is None
    with pytest.raises(ContextCollabValidationError):
        _lookup(h.storage, "retry", "other:1")
    with pytest.raises(ContextCollabValidationError):
        await _register(
            h.sync,
            _submission(
                h.storage, replace(h.entry, owner_user_id="other"), "retry", "entry:1"
            ),
        )
    opts = options("relay_distributed", {"max_rollout_num": 1}, request_id="retry")
    original = Submission.attach

    def crash(*args):
        original(*args)
        raise RuntimeError("attachment interrupted")

    monkeypatch.setattr(Submission, "attach", crash)
    with (
        actor_context_scope(product_actor()),
        pytest.raises(RuntimeError, match="attachment interrupted"),
    ):
        await _create_registered(
            h.sync, "entry:1", h.facade, "remaining", opts, h.binding
        )
    with h.storage.transaction() as db:
        assert db.query(TaskColletBinding).one().collet_id is None
        assert db.query(TaskInfoModel).count() == 1 and not db.query(ColletRow).count()
    monkeypatch.setattr(Submission, "attach", original)
    h.tasks._graph = TaskGraphService(h.repo)
    sync = CollaborationSync(h.storage, h.tasks, h.facade, h.bot)
    assert (await _register(sync, pending)).task_id == result.task_id
    with actor_context_scope(product_actor()):
        c = await _create_registered(
            sync, "entry:1", h.facade, "remaining", opts, h.binding
        )
        replay = await _create_registered(
            sync, "entry:1", h.facade, "remaining", opts, h.binding
        )
    with h.storage.transaction() as db:
        assert db.query(TaskColletBinding).one().collet_id == c.id == replay.id
        assert db.query(ColletRow).count() == db.query(TaskInfoModel).count() == 1


@pytest.mark.asyncio
async def test_pending_stop_fences_a_late_create(case):
    h = case
    registration = _submission(h.storage, h.entry, "pending", "entry:1")
    await _register(h.sync, registration)

    def control(key):
        return replace(
            h.entry,
            execution_config=dict(
                main_session_id="source", task_id="goal-1", request_id=key
            ),
        )

    with pytest.raises(TaskStateError):
        await h.sync.stop(control("stale"), "goal-1", "stop", "owner")
    assert (
        await h.sync.stop(control("pending"), "goal-1", "stop", "owner")
    ).status == Status.CANCELLED
    with pytest.raises(ContextCollabValidationError):
        await create(h, key="pending")
    with h.storage.transaction() as db:
        row = db.query(TaskColletBinding).one()
        assert not row.active and row.collet_id is None
    assert h.repo.load_graph("goal-1").status == Status.CANCELLED


@pytest.fixture
def entry_app(case, monkeypatch):
    from agentclaw.community.adapters.http.task import goal_entry
    from agentclaw.community.api.task.task_service import TaskServiceProtocol
    from agentclaw.community.adapters.http.task.router import router
    from agentclaw.community.core.task.context_collab.collaboration import (
        CandidateScope,
    )
    from agentclaw.community.adapters.http.app import _domain_error_handler
    from agentclaw.community.core.errors import DomainError
    from agentclaw.community.adapters.http.auth.dependencies import get_current_user
    from agentclaw.community.api.task.task_artifact_service import (
        TaskArtifactApiServiceProtocol,
    )
    from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
    from .test_task_scenario_http import body

    h = case
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(product_profiles.router)
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        staffId="visitor"
    )
    h.sid = "agent:main:session:abc:user:visitor"
    from agentclaw.community.core.repository.implementations.task.task_artifact_repository import (
        TaskArtifactRepository,
    )
    from agentclaw.community.core.task.task_context.task_artifact.artifact_api_service import (
        TaskArtifactApiService,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.artifacts import (
        HostArtifacts,
    )

    h.sync.frontend = SimpleNamespace(get=lambda: "https://example.org")
    h.artifacts = TaskArtifactApiService(h.repo, TaskArtifactRepository(h.storage.db))
    h.sync.artifact_reader = h.dsl.artifact_reader = HostArtifacts(h.storage)
    h.bot.get_session_runtime_status.return_value = SimpleNamespace(
        session_id=h.sid, found=True
    )
    h.chat = AsyncMock()
    h.chat.get_owned_chat_session.return_value = {"id": h.sid}
    injector = Injector(auto_bind=False)
    for k, v in [
        (ProductProfileServiceProtocol, h.facade),
        (TaskServiceProtocol, h.tasks),
        (CollaborationSync, h.sync),
        (ExpertChatServiceProtocol, h.chat),
        (TaskArtifactApiServiceProtocol, h.artifacts),
    ]:
        injector.binder.bind(k, to=v)
    attach_injector(app, injector)
    h.obj = body()
    h.obj["collaboration"]["request_id"] = FIRST_KEY
    hook = CandidateHook()
    hook.scope = CandidateScope("allowlist", ("a:1", "b:1"))
    hook.resolve_target = lambda ref, selector, scope: "b:1"
    h.dsl.candidate_scopes.hooks[h.obj["candidate_scope_hook"]] = hook
    h.host.results["recruit"] = {"participants": ["b:1"]}
    h.registration = {
        "owner_user_id": "visitor",
        "owner_bot_id": "entry:1",
        "task_spec": {"context": {"title": "Goal"}, "goal": {"objective": "original"}},
        "execution_config": {
            "task_type": "dynamic",
            "orchestration_mode": "context_collab",
            "request_id": FIRST_KEY,
            "main_session_id": h.sid,
        },
    }
    return app


FIRST_KEY = "goal-11111111-aaaa-4aaa-aaaa-111111111111"
SECOND_KEY = "goal-22222222-bbbb-4bbb-bbbb-222222222222"
TASKS = "/api/v1/collaboration/tasks"
CREATE = "/api/v1/collaboration/task/products/collets"


def publish_evidence(h, cid):
    state = h.storage.read(cid, h.actor)
    dispatch = next(d for d in state.dispatches.values() if d["status"] == "RUNNING")
    return h.dsl.artifact_reader.put(
        cid,
        dispatch["task_id"],
        dispatch["dispatch_id"],
        next(iter(dispatch["members"])),
        "publish",
        "evidence",
        "actual proof",
    )["artifact_id"]


def post(client, path, body, params=None):
    response = client.post(path, json=body, params=params)
    assert response.status_code == 200, response.text[:500]
    return response.json()["data"]


@pytest.mark.asyncio
async def test_http_goal_entry_rounds_and_dashboard(case, entry_app):
    h = case
    with TestClient(entry_app) as client:

        def dashboard():
            return client.get(TASKS + "/dashboard?task_id=goal-1").json()["data"]

        root = dict(task_id="goal-1", node_id="goal-1")
        for index, key in enumerate((FIRST_KEY, SECOND_KEY)):
            h.registration["execution_config"]["request_id"] = key
            h.obj["collaboration"]["request_id"] = key
            for _ in range(2):
                assert (
                    post(client, TASKS + "/execute", h.registration)["task_id"]
                    == "goal-1"
                )
            cid = post(client, CREATE, h.obj)["id"]
            assert post(client, CREATE, h.obj)["id"] == cid
            await h.dsl.worker.drive(cid, product_actor())
            c = SimpleNamespace(id=cid)
            artifact_id = publish_evidence(h, cid)
            await finish(
                h,
                c,
                event="propose_finish",
                body={"evidence_refs": [artifact_id]},
                request=key + "-finish",
            )
            await finish(
                h,
                c,
                request=key + "-end",
                body={"artifacts": [{"artifact_id": artifact_id}]},
            )
            await h.dsl.worker.drive(cid, product_actor())
            await h.sync.sync(cid)
            assert h.bot.send_message.await_count == index + 1
            assert (
                "workspace/chat?section=managed&bot=b%3A1"
                in h.bot.send_message.await_args.kwargs["message"]
            )
            data = dashboard()
            assert len(data["tasks"]) == index + 2
            manifests = [a for node in data["tasks"] for a in node["artifacts"]]
            assert len(manifests) == index + 1
            assert manifests[-1]["content"]["text"] == "actual proof"
            assert manifests[-1]["artifact_id"] != artifact_id
            assert (
                h.dsl.artifact_reader.get(artifact_id, cid)["content"] == "actual proof"
            )
            assert data["extend_props"]["collet_status"] == "SUCCEEDED"
            rev = data["extend_props"]["collet_revision"]
            params = dict(main_session_id=h.sid, collet_id=cid, collet_revision=rev)
            h.registration["execution_config"].update(task_id="goal-1", **params)
        verdict = dict(
            root,
            acceptance_result={"verdict": "DONE"},
            output_patch={"final_conclusion": "verified"},
        )
        for bad in [
            dict(params, collet_revision=rev - 1),
            dict(params, main_session_id="other"),
        ]:
            assert (
                client.post(
                    TASKS + "/nodes/update", json=verdict, params=bad
                ).status_code
                >= 400
            )
        assert (
            post(client, TASKS + "/nodes/update", verdict, params)["new_status"]
            == "SUCCESS"
        )
        assert dashboard()["output"]["final_conclusion"] == "verified"


def test_http_goal_auth_and_stop(case, entry_app):
    h = case
    with TestClient(entry_app) as client:
        assert client.post(CREATE, json=h.obj).status_code >= 400
        assert (
            client.post(
                TASKS + "/execute",
                json={**h.registration, "owner_bot_id": "bare"},
            ).status_code
            >= 400
        )
        h.bot.get_session_runtime_status.return_value.found = False
        assert (
            client.post(
                TASKS + "/execute",
                json={**h.registration, "owner_bot_id": "entry:visitor"},
            ).status_code
            == 403
        )
        post(client, TASKS + "/execute", h.registration)
        h.chat.get_owned_chat_session.assert_awaited_once()
        params = dict(main_session_id=h.sid, request_id=FIRST_KEY)
        assert post(client, TASKS + "/goal-1/stop", {}, params)["status"] == "CANCELLED"
        assert client.post(CREATE, json=h.obj).status_code >= 400


def test_product_listener_is_wired_to_shared_runtime(test_injector):
    from agentclaw.community.api.task.task_service import TaskServiceProtocol
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
        DslProductRuntime,
    )
    from agentclaw.community.kernel.lifecycle import Lifecycle

    sync = test_injector.get(CollaborationSync)
    assert isinstance(sync, Lifecycle)
    assert sync.tasks is test_injector.get(TaskServiceProtocol)
    assert sync.storage is test_injector.get(DslProductRuntime).storage
    assert sync.products is test_injector.get(ProductProfileServiceProtocol)


def test_unscoped_and_mismatched_bot_cannot_claim_registration(
    case, entry_app
):
    h = case
    with TestClient(entry_app) as client:
        post(client, TASKS + "/execute", h.registration)
        body = dict(h.obj)
        body.pop("candidate_scope_hook")
        assert client.post(CREATE, json=body).status_code >= 400
        mismatch = dict(h.obj, initiator_bot_uuid="other:1")
        assert client.post(CREATE, json=mismatch).status_code >= 400
        with h.storage.transaction() as db:
            assert db.query(TaskColletBinding).one().collet_id is None


@pytest.mark.asyncio
async def test_http_block_resume_owner_stop_and_repair(case, entry_app, monkeypatch):
    from agentclaw.community.plugin_api.auth import AuthPlugin
    from agentclaw.community.adapters.http.task import goal_entry

    h = case
    with TestClient(entry_app) as client:
        post(client, TASKS + "/execute", h.registration)
        with monkeypatch.context() as m:
            m.setattr(h.sync, "sync", AsyncMock(side_effect=TimeoutError()))
            cid = post(client, CREATE, h.obj)["id"]
        assert h.sync.due() == [cid]
        await h.dsl.worker.drive(cid, product_actor())
        await finish(
            h,
            SimpleNamespace(id=cid),
            event="report_blocked",
            body={"reason": "missing order"},
        )
        await h.sync.sync(cid)
        p = h.repo.load_graph("goal-1").extend_props
        params = {
            "main_session_id": h.sid,
            "collet_id": cid,
            "collet_revision": p["collet_revision"],
        }
        root = dict(task_id="goal-1", node_id="goal-1")
        path = TASKS + "/nodes/update"
        hung = dict(
            root, status="HUNG", failure_reason="waiting_for_user_input: order number"
        )
        assert post(client, path, hung, params)["new_status"] == "HUNG"
        resume = dict(root, status="RUNNING")
        assert client.post(path, json=resume, params=params).status_code >= 400
        assert (
            post(client, path, resume, dict(params, user_replied="true"))["new_status"]
            == "RUNNING"
        )
        auth = AsyncMock()
        entry_app.state.injector.binder.bind(AuthPlugin, to=auth)
        user = SimpleNamespace(
            id="me", staffId="wrong", operatorName="test", nickName=None, tenantId=None
        )
        auth.resolve_user_from_request.return_value = user
        stop = TASKS + "/goal-1/stop"
        assert client.post(stop, json={}).status_code == 403
        user.staffId = "visitor"
        assert post(client, stop, {})["status"] == "CANCELLED"
        assert h.storage.read(cid, h.actor).collet["stopped"]
        assert not h.sync.due()
        assert goal_entry.formal("goal-not-a-reservation") is False


@pytest.mark.asyncio
async def test_http_registered_goal_query_fallback_and_session_isolation(case, entry_app):
    import json

    h = case
    h.registration["task_spec"]["goal"]["objective"] = "clean goal query"
    h.obj["collaboration"]["parameters"].pop("target_bot")
    h.obj["content"] = "用户原话：clean goal query\n背景：400字已完成的前序排查过程"
    with TestClient(entry_app) as client:
        post(client, TASKS + "/execute", h.registration)
        cid = post(client, CREATE, h.obj)["id"]
        assert (
            h.storage.read(cid, h.actor).snapshot["task_recruitment"]["initial_search_query"]
            == "clean goal query"
        )
        await h.dsl.worker.drive(cid, product_actor())
        state = h.storage.read(cid, h.actor)
        rid = state.heads()[0]["id"]
        sid_stage = state.stages[0]["id"]

        for bad_params in (None, {"main_session_id": "agent:main:session:other:user:visitor"}):
            assert client.get(f"{CREATE}/{cid}/rollouts", params=bad_params).status_code == 403
            assert (
                client.get(
                    f"/api/v1/collaboration/task/products/stages/{sid_stage}/messages",
                    params=bad_params,
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/v1/collaboration/task/products/rollouts/{rid}/interactive",
                    params=bad_params,
                    json={
                        "interactive_uuid": "other-stop",
                        "interactive_context": json.dumps({"kind": "stop"}),
                    },
                ).status_code
                == 403
            )
        assert not h.storage.read(cid, h.actor).collet["stopped"]

        owner_params = {"main_session_id": h.sid}
        assert client.get(f"{CREATE}/{cid}/rollouts", params=owner_params).status_code == 200
        assert (
            client.get(
                f"/api/v1/collaboration/task/products/stages/{sid_stage}/messages",
                params=owner_params,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/collaboration/task/products/rollouts/{rid}/interactive",
                params=owner_params,
                json={
                    "interactive_uuid": "owner-stop",
                    "interactive_context": json.dumps({"kind": "stop"}),
                },
            ).status_code
            == 200
        )
        assert h.storage.read(cid, h.actor).collet["stopped"]
        from fastapi import HTTPException
        from agentclaw.community.adapters.http.task import goal_entry
        from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
            ActorContext,
        )
        from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
            PrincipalRef,
        )

        await goal_entry.authorize_product_access(
            SimpleNamespace(app=entry_app), stage_rollout_id=999999
        )

        with actor_context_scope(ActorContext(PrincipalRef("human", "wrong"), "api")):
            with pytest.raises(HTTPException) as exc:
                await goal_entry.authorize_product_access(
                    SimpleNamespace(app=entry_app), stage_rollout_id=sid_stage
                )
            assert exc.value.status_code == 403
        with actor_context_scope(ActorContext(PrincipalRef("human", "visitor"), "api")):
            await goal_entry.authorize_product_access(
                SimpleNamespace(app=entry_app), stage_rollout_id=sid_stage
            )

        ordinary = {
            "initiator_bot_uuid": "entry:1",
            "content": "ordinary",
            "collaboration": {
                "mode": "CollabModeHandOff",
                "request_id": "ordinary-collet-1",
                "parameters": {"max_rollout_num": 1, "max_stages": 8},
            },
        }
        ordinary_cid = post(client, CREATE, ordinary)["id"]
        assert client.get(f"{CREATE}/{ordinary_cid}/rollouts").status_code == 200
