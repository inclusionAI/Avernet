import json

import pytest

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.todos.services.todo_product_progress_service import (
    parse_product_rollouts,
)


from .fixtures import inline, options, finish


@pytest.mark.asyncio
async def test_existing_facade_template_multi_root_and_inheritance(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "central", "", collaboration=options()
    )
    collet = await h.facade.create_product_collet(profile.id, "ship feature")
    heads = await h.facade.query_collet_rollout(collet.id, False)
    assert len(heads) == 2
    history = await h.facade.query_collet_rollout(collet.id, True)
    for rollouts in (heads, history):
        assert rollouts.current_rollout_id == heads[0].rollout_id
        assert (
            parse_product_rollouts(rollouts).current_rollout_id == heads[0].rollout_id
        )
    assert all(type(r) is ColletRollout for r in heads)
    assert len({r.content for r in heads}) == 2
    assert all(type(stage) is StageRollout for head in heads for stage in head.stages)
    await h.dsl.worker.drive(collet.id, h.actor)
    assert len([c for c in h.host.calls if c[0] == "dispatch"]) == 2
    await finish(h, collet)
    await h.dsl.worker.drive(collet.id, h.actor)
    await finish(h, collet, request="report-2")
    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    assert state.collet["status"] == "SUCCEEDED"
    assert all(not d["payload"]["relay_grant"] for d in state.dispatches.values())


@pytest.mark.asyncio
async def test_collet_override_no_profile_mutation_and_create_receipt(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "central", "", collaboration=options()
    )
    override = inline('single(candidates=["bot-a"])', request_id="create-1")
    collet = await h.facade.create_product_collet(
        profile.id, "one", collaboration=override
    )
    replay = await h.facade.create_product_collet(
        profile.id, "one", collaboration=override
    )
    assert replay.id == collet.id
    assert len(await h.facade.query_collet_rollout(collet.id, False)) == 1
    assert (
        await h.facade.create_product_profile("central", "")
    ).definition == profile.definition
    with pytest.raises(Conflict):
        await h.facade.create_product_collet(
            profile.id, "changed", collaboration=override
        )


@pytest.mark.asyncio
async def test_confirmed_error_adds_dispatch_not_task_and_budget(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "single", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "one")
    for index in range(3):
        await h.dsl.worker.drive(collet.id, h.actor)
        await finish(
            h,
            collet,
            event="report_error",
            body={"error_type": "execution_failed"},
            request=f"failure-{index}",
        )
    state = h.storage.read(collet.id, h.actor)
    assert len(state.tasks) == 1 and len(state.dispatches) == 3
    assert state.collet["status"] == "FAILED"


@pytest.mark.asyncio
async def test_worker_blocked_report_stores_reason_and_awaits_intervention(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "blocked", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "needs confirmation")
    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    assert "report_blocked" in dispatch["instruction"]
    assert "RUN_BLOCKED" in dispatch["instruction"]
    dispatch_count = len(state.dispatches)
    old_task = state.stages[0]["active_task_id"]

    result = await finish(
        h,
        collet,
        event="report_blocked",
        body={"reason": "需要 Human 确认是否可以删除生产数据"},
        request="blocked-1",
    )

    assert result == {"accepted": True, "status": "RUN_BLOCKED"}
    state = h.storage.read(collet.id, h.actor)
    stage = state.stages[0]
    assert state.tasks[old_task]["status"] == "RUN_BLOCKED"
    assert stage["status"] == "RUN_BLOCKED"
    assert stage["error_msg"] == "需要 Human 确认是否可以删除生产数据"
    assert len(state.dispatches) == dispatch_count
    await h.dsl.worker.drive(collet.id, h.actor)
    assert len(h.storage.read(collet.id, h.actor).dispatches) == dispatch_count
    rollout = (await h.facade.query_collet_rollout(collet.id, False))[0]
    assert rollout.status is StatusEnum.RUN_BLOCKED
    assert rollout.stages[0].status is StatusEnum.RUN_BLOCKED

    await h.facade.interactive(
        stage["rollout_id"],
        "blocked-retry",
        json.dumps(
            {
                "kind": "stage",
                "stage_rollout_id": stage["id"],
                "objective": "等待确认后继续",
            }
        ),
    )
    after = h.storage.read(collet.id, h.actor)
    recovered = next(s for s in after.stages if s["id"] == stage["id"])
    assert recovered["status"] == "RUNNING"
    assert recovered["error_msg"] == ""
    assert recovered["active_task_id"] != old_task
    assert after.tasks[old_task]["status"] == "SUPERSEDED"


@pytest.mark.asyncio
async def test_unknown_delivery_never_resends_on_restart(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "single", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "one")
    h.host.fail = "dispatch"
    with pytest.raises(RuntimeError):
        await h.dsl.worker.drive(collet.id, h.actor)
    h.host.fail = None
    await CollaborationWorker(h.storage, h.host).drive(collet.id, h.actor)
    assert len([c for c in h.host.calls if c[0] == "dispatch"]) == 1
    assert (
        next(iter(h.storage.read(collet.id, h.actor).dispatches.values()))["status"]
        == "DELIVERY_UNKNOWN"
    )


@pytest.mark.asyncio
async def test_each_root_latest_successor_and_precise_task_intervention(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "parallel",
        "",
        collaboration=inline(
            'multi_rollout(single(candidates=["bot-a"]),max_rollout_num=2)'
        ),
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    original = await h.facade.query_collet_rollout(c.id, False)
    a, b = [v.rollout_id for v in original]
    change = json.dumps({"kind": "rollout", "objective": "new goal"})
    await h.facade.interactive(a, "feedback-1", change)
    await h.facade.interactive(a, "feedback-1", change)
    heads = await h.facade.query_collet_rollout(c.id, False)
    assert len(heads) == 2
    assert {r.rollout_id for r in heads} != {a, b}
    assert b in {r.rollout_id for r in heads}
    assert len(await h.facade.query_collet_rollout(c.id)) == 3
    state = h.storage.read(c.id, h.actor)
    stage = next(s for s in state.stages if s["rollout_id"] == b)
    old = stage["active_task_id"]
    await h.facade.interactive(
        b,
        "feedback-stage",
        json.dumps(
            {"kind": "stage", "stage_rollout_id": stage["id"], "objective": "refined"}
        ),
    )
    after = h.storage.read(c.id, h.actor)
    new = next(s for s in after.stages if s["id"] == stage["id"])["active_task_id"]
    assert new != old and after.tasks[new]["predecessor_task_id"] == old
    assert len(after.rollouts) == 3


@pytest.mark.asyncio
async def test_open_discuss_real_group_contract(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "discussion",
        "",
        collaboration=options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 2, "max_participants": 2},
        ),
    )
    c = await h.facade.create_product_collet(p.id, "discuss")
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert len(state.stages) == 1 and len(state.tasks) == 1
    dispatch = next(iter(state.dispatches.values()))
    assert len(dispatch["members"]) == 2
    assert [c[0] for c in h.host.calls].count("group") == 1
    assert (
        len({c[2]["group"]["session_id"] for c in h.host.calls if c[0] == "dispatch"})
        == 1
    )


@pytest.mark.asyncio
async def test_distributed_first_worker_and_next_permission(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "relay", "", collaboration=options("relay_distributed", {"max_rollout_num": 1})
    )
    c = await h.facade.create_product_collet(p.id, "relay")
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    assert list(dispatch["members"]) == ["bot-a"]
    assert dispatch["payload"]["relay_grant"] == {
        "allowed_selection": ["single", "open"],
        "relay_stage": 1,
        "max_relay_stages": 8,
    }
    assert "custom-plan-next" in dispatch["instruction"]
    await finish(
        h,
        c,
        event="propose_next",
        body={
            "mode": "single",
            "participants": ["bot-b"],
            "objective": "next goal",
            "acceptance": ["tested"],
        },
        request="next",
    )
    await finish(h, c, request="first-done")
    await h.dsl.worker.drive(c.id, h.actor)
    assert len(h.storage.read(c.id, h.actor).tasks) == 2
    assert not any(c[0] == "plan" for c in h.host.calls)


@pytest.mark.asyncio
async def test_final_relay_hop_rejects_next_and_accepts_finish(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "relay",
        "",
        collaboration=options(
            "relay_distributed", {"max_rollout_num": 1, "max_stages": 1}
        ),
    )
    c = await h.facade.create_product_collet(p.id, "relay")
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    grant = dispatch["payload"]["relay_grant"]
    assert grant == {
        "allowed_selection": ["single", "open"],
        "relay_stage": 1,
        "max_relay_stages": 1,
    }
    with pytest.raises(Invalid, match="relay stage budget exhausted"):
        await finish(
            h,
            c,
            event="propose_next",
            body={
                "mode": "single",
                "participants": ["bot-b"],
                "objective": "next goal",
                "acceptance": ["tested"],
            },
            request="forbidden-next",
        )
    await finish(
        h,
        c,
        event="propose_finish",
        body={"evidence_refs": ["a" * 32]},
        request="finish",
    )
    await finish(h, c, request="final")
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert state.collet["status"] == "SUCCEEDED"
    assert len(state.tasks) == 1


@pytest.mark.asyncio
async def test_relay_chain_stops_at_second_budgeted_hop(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "relay",
        "",
        collaboration=options(
            "relay_distributed", {"max_rollout_num": 1, "max_stages": 2}
        ),
    )
    c = await h.facade.create_product_collet(p.id, "relay")
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(
        h,
        c,
        event="propose_next",
        body={
            "mode": "single",
            "participants": ["bot-b"],
            "objective": "second hop",
            "acceptance": ["tested"],
        },
        request="next",
    )
    await finish(h, c, request="first-done")
    await h.dsl.worker.drive(c.id, h.actor)
    second = next(
        d
        for d in h.storage.read(c.id, h.actor).dispatches.values()
        if d["payload"]["relay_grant"]["relay_stage"] == 2
    )
    assert second["payload"]["relay_grant"]["relay_stage"] == 2
    assert second["payload"]["relay_grant"]["max_relay_stages"] == 2
    with pytest.raises(Invalid, match="relay stage budget exhausted"):
        await finish(
            h,
            c,
            event="propose_next",
            body={
                "mode": "single",
                "participants": ["bot-a"],
                "objective": "third hop",
                "acceptance": ["not allowed"],
            },
            request="forbidden-third",
        )
    await finish(
        h,
        c,
        event="propose_finish",
        body={"evidence_refs": ["a" * 32]},
        request="finish",
    )
    await finish(h, c, request="second-done")
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert state.collet["status"] == "SUCCEEDED"
    assert len(state.tasks) == 2


@pytest.mark.asyncio
async def test_final_relay_hop_without_decision_rejects_report_without_failing(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "relay",
        "",
        collaboration=options(
            "relay_distributed", {"max_rollout_num": 1, "max_stages": 1}
        ),
    )
    c = await h.facade.create_product_collet(p.id, "relay")
    await h.dsl.worker.drive(c.id, h.actor)
    with pytest.raises(Conflict, match="relay_decision_required"):
        await finish(h, c, request="done-without-finish")
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert state.collet["status"] == "RUNNING"
    assert state.stages[0]["status"] == "RUNNING"


@pytest.mark.asyncio
async def test_authenticated_caller_needs_no_product_grant_but_host_is_required(
    runtime,
):
    h = runtime
    with actor_context_scope(
        ActorContext(PrincipalRef("human", "another-user"), "test")
    ):
        profile = await h.facade.create_product_profile(
            "no-grant-required", "", collaboration=options()
        )
        assert profile.id > 0
    p = await h.facade.create_product_profile("good", "", collaboration=options())
    h.host.fail = "require"
    with pytest.raises(RuntimeError):
        await h.facade.create_product_collet(p.id, "goal")
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRow,
    )

    with h.storage.transaction() as session:
        assert h.storage.query(session, ColletRow).count() == 0


@pytest.mark.asyncio
async def test_stage_messages_preserve_existing_facade_limit_contract(runtime):
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabValidationError as Invalid,
    )

    h = runtime
    profile = await h.facade.create_product_profile(
        "stage-limits", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "goal")
    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    stage_id = state.stages[0]["id"]
    details = await h.facade.query_stage_rollout_details(stage_id, limit=200)
    assert details.stage_rollout_id == stage_id
    calls = [c for c in h.host.calls if c[0] == "messages"]
    assert len(calls) == 1 and calls[0][2]["limit"] == 200
    for limit in (0, 201, True):
        with pytest.raises(Invalid):
            await h.facade.query_stage_rollout_details(stage_id, limit=limit)
    assert len([c for c in h.host.calls if c[0] == "messages"]) == 1


@pytest.mark.asyncio
async def test_engine_probe_preserves_legacy_auth_and_scalar_validation(runtime):
    import asyncio
    from contextvars import Context

    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabValidationError as Invalid,
    )

    for identity in (0, True, "1", {}, [], 9223372036854775808):
        with pytest.raises(Invalid):
            await runtime.facade.query_stage_rollout_details(identity)
    with pytest.raises(Forbidden, match="authenticated actor scope"):
        await Context().run(asyncio.create_task, runtime.facade.query_collet_rollout(0))


@pytest.mark.asyncio
async def test_stage_rows_persist_assignee_and_real_route(runtime):
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        StageRolloutRow,
    )

    h = runtime
    profile = await h.facade.create_product_profile(
        "stage-facts", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "one")
    with h.storage.transaction() as session:
        before = h.storage.query(session, StageRolloutRow).one()
        assert (before.assignee_type, before.assignee_uuid) == ("bot", "bot-a")
        assert before.session_id == ""

    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    dispatch = next(d for d in state.dispatches.values() if d["status"] == "RUNNING")
    operation_id = next(iter(dispatch["members"].values()))["operation_id"]
    with h.storage.transaction() as session:
        after = h.storage.query(session, StageRolloutRow).one()
        assert after.session_id == operation_id


@pytest.mark.asyncio
async def test_stage_row_persists_input_acceptance_and_artifacts(runtime):
    import json

    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        StageRolloutRow,
    )

    h = runtime
    profile = await h.facade.create_product_profile(
        "evidence-facts", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "one")
    with h.storage.transaction() as session:
        before = h.storage.query(session, StageRolloutRow).one()
        assert before.input == "one\n候选 1/1：独立探索并保留本候选证据。"
        assert json.loads(before.acceptances) == []
        assert json.loads(before.artifacts) == []

    await h.dsl.worker.drive(collet.id, h.actor)
    await finish(h, collet)
    with h.storage.transaction() as session:
        after = h.storage.query(session, StageRolloutRow).one()
        assert after.input == "one\n候选 1/1：独立探索并保留本候选证据。"
        assert json.loads(after.acceptances) == [
            {
                "condition": "完成目标并提交可验证产物",
                "passed": True,
                "reason": "deterministic artifact evidence accepted",
            }
        ]
        assert json.loads(after.artifacts) == [
            {"artifact_id": "artifact-1", "type": "text"}
        ]


@pytest.mark.asyncio
async def test_group_stage_row_persists_coordinator_and_shared_session(runtime):
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        StageRolloutRow,
    )

    h = runtime
    profile = await h.facade.create_product_profile(
        "group-facts",
        "",
        collaboration=options(
            "open_discuss",
            {
                "discussion_mode": "group",
                "min_participants": 2,
                "max_participants": 2,
            },
        ),
    )
    collet = await h.facade.create_product_collet(profile.id, "discuss")
    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    stage = state.stages[0]
    task = state.tasks[stage["active_task_id"]]
    with h.storage.transaction() as session:
        row = h.storage.query(session, StageRolloutRow).one()
        assert (row.assignee_type, row.assignee_uuid) == (
            "bot",
            task["spec"]["roster"][0],
        )
        assert row.session_id == task["spec"]["group"]["session_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "roots", "tasks"),
    [
        ('multi_rollout(single(candidates=["bot-a"]),max_rollout_num=3)', 3, 3),
        (
            'parallel(multi_rollout(single(candidates=["bot-a"]),max_rollout_num=3),single(candidates=["bot-b"]))',
            1,
            4,
        ),
    ],
)
async def test_max_rollout_num_materializes_all_root_and_nested_candidates(
    runtime, source, roots, tasks
):
    h = runtime
    profile = await h.facade.create_product_profile(
        "width", "", collaboration=inline(source)
    )
    collet = await h.facade.create_product_collet(profile.id, "goal")
    state = h.storage.read(collet.id, h.actor)
    assert len(state.rollouts) == roots
    assert len(state.tasks) == tasks
    await CollaborationWorker(h.storage, h.host).drive(collet.id, h.actor)
    assert len([call for call in h.host.calls if call[0] == "dispatch"]) == tasks
    for i in range(tasks):
        await finish(h, collet, request=f"candidate-{i}")
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"
