"""Real SQL restart, fencing, frozen configuration and transaction regressions."""

from dataclasses import replace
import asyncio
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
from agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff import (
    HandoffSkillBindings,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
    CollaborationTemplateAdmin,
    CollaborationTemplateCreate,
    CollaborationTemplatePatch,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.templates import (
    CollaborationTemplate,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collaboration_models import (
    CollaborationTemplateRow,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
    ColletRolloutRow,
    EventRow,
)
from .fixtures import inline, options, finish


async def single(h, name="single", source='single(candidates=["bot-a"])'):
    profile = await h.facade.create_product_profile(
        name, "", collaboration=inline(source)
    )
    collet = await h.facade.create_product_collet(profile.id, "goal")
    return profile, collet


def counts(h):
    with h.storage.transaction() as session:
        return h.storage.query(session, ColletRow).count(), h.storage.query(
            session, ColletRolloutRow
        ).count()


@pytest.mark.asyncio
async def test_template_defaults_survive_canonical_database_roundtrip(runtime):
    h = runtime
    for name, expected in [("relay_central", 5), ("relay_distributed", 1)]:
        p = await h.facade.create_product_profile(
            name, "", collaboration=options(name, {})
        )
        # options helper defaults to 2; explicitly exercise omitted params.
        default = replace(
            options(name), selection={**options(name).selection, "parameters": {}}
        )
        p = await h.facade.create_product_profile(
            name + "-defaults", "", collaboration=default
        )
        c = await h.facade.create_product_collet(p.id, "goal")
        assert len(h.storage.read(c.id, h.actor).rollouts) == expected


@pytest.mark.asyncio
async def test_workflow_dependencies_manual_review_and_precise_invalidation(runtime):
    h = runtime
    bindings = {
        "workflow": {
            "stages": [
                {
                    "name": "a",
                    "objective": "first",
                    "candidates": ["bot-a"],
                    "depends_on": [],
                    "acceptance": ["tested"],
                    "need_manual_review": True,
                },
                {
                    "name": "b",
                    "objective": "second",
                    "candidates": ["bot-b"],
                    "depends_on": ["a"],
                    "acceptance": ["tested"],
                },
            ]
        }
    }
    p = await h.facade.create_product_profile(
        "dag",
        "",
        collaboration=replace(
            options("workflow", {"max_rollout_num": 1}), bindings=bindings
        ),
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c)
    s = h.storage.read(c.id, h.actor)
    assert (
        len(s.stages) == 1
        and next(iter(s.tasks.values()))["status"] == "AWAITING_REVIEW"
    )
    await h.facade.approve_stage_review(s.stages[0]["id"], "review-1")
    await h.dsl.worker.drive(c.id, h.actor)
    s = h.storage.read(c.id, h.actor)
    assert len(s.stages) == 2
    dependency = s.tasks[s.stages[1]["active_task_id"]]["spec"]["dependencies"][0]
    assert (
        dependency["accepted_attempt_id"]
        and dependency["artifact_refs"][0]["artifact_id"] == "artifact-1"
    )
    root = s.rollouts[0]["id"]
    stage = s.stages[0]
    await h.facade.interactive(
        root,
        "change-a",
        json.dumps(
            {
                "kind": "stage",
                "stage_rollout_id": stage["id"],
                "objective": "replacement",
            }
        ),
    )
    s = h.storage.read(c.id, h.actor)
    assert s.stages[1]["status"] == "BLOCKED"
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c, request="new-a")
    await h.facade.approve_stage_review(stage["id"], "review-2")
    s = h.storage.read(c.id, h.actor)
    replacement = s.tasks[s.stages[1]["active_task_id"]]
    assert (
        replacement["predecessor_task_id"]
        and replacement["spec"]["dependencies"][0]["task_id"]
        == s.stages[0]["active_task_id"]
    )
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c, request="b-done")
    assert h.storage.read(c.id, h.actor).collet["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_preflight_failure_is_not_unknown_and_invalid_route_is_unknown(runtime):
    h = runtime
    _, c = await single(h)
    h.host.fail = "require"
    with pytest.raises(RuntimeError):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.host.calls
    s = h.storage.read(c.id, h.actor)
    assert next(iter(s.dispatches.values()))["status"] == "RESERVED"
    h.host.fail = None
    original = h.host.execute

    async def invalid_route(kind, key, payload, actor):
        if kind == "dispatch":
            return {"route": {"provider": "recording"}}
        return await original(kind, key, payload, actor)

    h.host.execute = invalid_route
    with pytest.raises(Invalid):
        await h.dsl.worker.drive(c.id, h.actor)
    s = h.storage.read(c.id, h.actor)
    assert next(iter(s.dispatches.values()))["status"] == "DELIVERY_UNKNOWN"
    h.host.execute = original
    assert await h.dsl.worker.drive(c.id, h.actor) == 0


@pytest.mark.asyncio
async def test_stop_late_route_cancel_and_restart_no_resend(runtime):
    h = runtime
    _, c = await single(h)
    work = h.storage.mutate(c.id, h.actor, "dispatch", h.dsl.worker._claim)
    state = h.storage.read(c.id, h.actor)
    root = state.rollouts[0]["id"]
    await h.facade.interactive(root, "stop-1", json.dumps({"kind": "stop"}))
    h.storage.mutate(
        c.id,
        h.actor,
        "dispatch",
        lambda s: h.dsl.worker._finish(
            s, work, {"route": {"provider": "recording", "session_id": "real-session"}}
        ),
    )
    original = h.host.execute

    async def cancel(kind, key, payload, actor):
        if kind == "cancel":
            h.host.calls.append((kind, key, payload, actor))
            return {"confirmed": True}
        return await original(kind, key, payload, actor)

    h.host.execute = cancel
    await CollaborationWorker(h.storage, h.host).drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert state.collet["stopped"] and state.collet["status"] == "CANCELLED"
    assert next(iter(state.dispatches.values()))["status"] == "CANCELLED"
    assert [call[0] for call in h.host.calls] == ["cancel"]


@pytest.mark.asyncio
async def test_routeless_unknown_stop_can_be_human_settled_and_leaves_pending(runtime):
    h = runtime
    _, c = await single(h)
    work = h.storage.mutate(c.id, h.actor, "dispatch", h.dsl.worker._claim)
    state = h.storage.read(c.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    bot = next(iter(dispatch["members"]))

    def routeless_unknown(snapshot):
        member = snapshot.dispatches[work["attempt_id"]]["members"][work["bot"]]
        member["status"] = "UNKNOWN"
        member["route"] = None
        snapshot.dispatches[work["attempt_id"]]["status"] = "DELIVERY_UNKNOWN"

    h.storage.mutate(c.id, h.actor, "dispatch", routeless_unknown)
    await h.facade.interactive(
        state.rollouts[0]["id"], "routeless-stop-0", json.dumps({"kind": "stop"})
    )
    before_settlement = h.storage.read(c.id, h.actor)
    assert (
        before_settlement.dispatches[work["attempt_id"]]["status"] == "CANCEL_PENDING"
    )
    assert (
        before_settlement.dispatches[work["attempt_id"]]["members"][bot]["status"]
        == "UNKNOWN"
    )
    assert c.id in h.storage.pending(100)
    stop = {
        "kind": "stop",
        "settle_routeless": [
            {
                "attempt_id": work["attempt_id"],
                "bot": bot,
                "operation_id": work["operation_id"],
            }
        ],
    }
    result = await h.facade.interactive(
        state.rollouts[0]["id"], "routeless-stop-1", json.dumps(stop)
    )
    assert result.type.value == "SHUTDOWN"
    settled = h.storage.read(c.id, h.actor)
    saved_dispatch = settled.dispatches[work["attempt_id"]]
    assert saved_dispatch["status"] == "CANCELLED"
    assert saved_dispatch["members"][bot]["status"] == "CANCELLED"
    assert saved_dispatch["members"][bot]["route"] is None
    assert saved_dispatch["members"][bot]["stop_settlement"] == "HUMAN_SETTLED"
    with h.storage.transaction() as session:
        root = session.get(ColletRow, c.id)
        settlement_events = (
            h.storage.query(session, EventRow)
            .filter_by(
                collab_context_id=root.collab_context_id,
                event_kind="collaboration_dsl.routeless_stop_settled",
            )
            .all()
        )
        settlement_payload = json.loads(settlement_events[0].payload)
        settlement_count = len(settlement_events)
    assert settlement_count == 1
    assert settlement_payload == {
        "kind": "routeless_stop_settled",
        "attempt_id": work["attempt_id"],
        "bot": bot,
        "operation_id": work["operation_id"],
    }
    assert c.id not in h.storage.pending(100)

    replay = await h.facade.interactive(
        state.rollouts[0]["id"], "routeless-stop-1", json.dumps(stop)
    )
    assert replay.type.value == "SHUTDOWN"


@pytest.mark.asyncio
async def test_routeless_stop_settlement_rejects_a_mismatched_operation(runtime):
    h = runtime
    _, c = await single(h)
    work = h.storage.mutate(c.id, h.actor, "dispatch", h.dsl.worker._claim)
    state = h.storage.read(c.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    bot = next(iter(dispatch["members"]))

    def routeless_unknown(snapshot):
        member = snapshot.dispatches[work["attempt_id"]]["members"][work["bot"]]
        member["status"] = "UNKNOWN"
        member["route"] = None
        snapshot.dispatches[work["attempt_id"]]["status"] = "DELIVERY_UNKNOWN"

    h.storage.mutate(c.id, h.actor, "dispatch", routeless_unknown)
    stop = {
        "kind": "stop",
        "settle_routeless": [
            {
                "attempt_id": work["attempt_id"],
                "bot": bot,
                "operation_id": "not-the-reserved-operation",
            }
        ],
    }
    with pytest.raises(Invalid):
        await h.facade.interactive(
            state.rollouts[0]["id"], "routeless-stop-mismatch", json.dumps(stop)
        )
    assert (
        h.storage.read(c.id, h.actor).dispatches[work["attempt_id"]]["status"]
        == "DELIVERY_UNKNOWN"
    )


@pytest.mark.asyncio
async def test_unknown_reconcile_requires_proof_of_original_operation(runtime):
    h = runtime
    _, c = await single(h)
    h.host.fail = "dispatch"
    with pytest.raises(RuntimeError):
        await h.dsl.worker.drive(c.id, h.actor)
    s = h.storage.read(c.id, h.actor)
    d = next(iter(s.dispatches.values()))
    h.host.fail = None
    original = h.host.execute

    async def reconcile(kind, key, payload, actor):
        if kind == "reconcile":
            return {"route": {"provider": "recording", "session_id": key}}
        return await original(kind, key, payload, actor)

    h.host.execute = reconcile
    assert await h.dsl.worker.reconcile_delivery(
        c.id, d["dispatch_id"], "bot-a", h.actor
    ) == {"resolved": True}
    assert len([c for c in h.host.calls if c[0] == "dispatch"]) == 1
    assert (
        next(iter(h.storage.read(c.id, h.actor).dispatches.values()))["status"]
        == "RUNNING"
    )


@pytest.mark.asyncio
async def test_frozen_template_bindings_and_receipt_survive_offline_and_config_removal(
    runtime,
):
    h = runtime
    selected = options("relay_central", {"max_rollout_num": 1})
    p = await h.facade.create_product_profile("frozen", "", collaboration=selected)
    create = CollaborationOptions(request_id="create-1")
    c = await h.facade.create_product_collet(p.id, "goal", collaboration=create)
    with h.storage.transaction(write=True) as session:
        session.query(CollaborationTemplateRow).filter_by(
            template_key="relay_central"
        ).update({"status": "OFFLINE"})
    assert (
        await h.facade.create_product_profile("frozen", "", collaboration=selected)
    ).id == p.id
    assert (
        await h.facade.create_product_collet(
            p.id, "other", collaboration=CollaborationOptions(bindings={})
        )
    ).id != c.id
    h.dsl.settings = None
    assert (
        await h.facade.create_product_collet(p.id, "goal", collaboration=create)
    ).id == c.id
    with pytest.raises(Invalid):
        await h.facade.create_product_collet(p.id, "new")


@pytest.mark.asyncio
async def test_skill_rename_only_affects_new_collet_and_not_retry_or_successor(runtime):
    h = runtime
    p, c = await single(h)
    new_skills = HandoffSkillBindings(
        tuple(
            replace(b, skill_name="renamed-" + b.operation.replace("_", "-"))
            for b in h.settings.skills.bindings
        )
    )
    h.dsl.settings = replace(h.settings, skills=new_skills)
    c2 = await h.facade.create_product_collet(p.id, "new")
    s = h.storage.read(c.id, h.actor)
    s2 = h.storage.read(c2.id, h.actor)
    assert "renamed-" not in next(iter(s.dispatches.values()))["instruction"]
    assert "renamed-" in next(iter(s2.dispatches.values()))["instruction"]
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c, event="report_error", body={"error_type": "failed"})
    await h.facade.interactive(
        s.rollouts[0]["id"],
        "feedback",
        json.dumps({"kind": "rollout", "objective": "next"}),
    )
    assert all(
        "renamed-" not in d["instruction"]
        for d in h.storage.read(c.id, h.actor).dispatches.values()
    )


@pytest.mark.asyncio
async def test_receipt_conflict_late_report_and_unassigned_bot(runtime):
    h = runtime
    _, c = await single(h)
    await h.dsl.worker.drive(c.id, h.actor)
    s = h.storage.read(c.id, h.actor)
    d = next(iter(s.dispatches.values()))
    await finish(
        h, c, event="report_error", body={"error_type": "failed"}, request="err"
    )
    with actor_context_scope(ActorContext(PrincipalRef("bot", "bot-a"), "signed")):
        late = await h.dsl.task_command(
            c.id,
            "late",
            d["task_id"],
            d["dispatch_id"],
            "report_final",
            {"artifacts": [{"artifact_id": "late"}]},
        )
        assert late == {"accepted": False, "late": True}
        with pytest.raises(Conflict):
            await h.dsl.task_command(
                c.id,
                "err",
                d["task_id"],
                d["dispatch_id"],
                "report_error",
                {"error_type": "different"},
            )
    with actor_context_scope(ActorContext(PrincipalRef("bot", "intruder"), "signed")):
        with pytest.raises(Forbidden):
            await h.dsl.task_command(
                c.id, "read", d["task_id"], d["dispatch_id"], "read_dependencies", {}
            )


@pytest.mark.asyncio
async def test_map_concurrency_survives_worker_restart(runtime):
    h = runtime
    _, c = await single(
        h,
        source='map(single(candidates=["bot-a"],objective=$item),items=["one","two","three"],max_items=3,max_concurrency=1)',
    )
    for i in range(3):
        await CollaborationWorker(h.storage, h.host).drive(c.id, h.actor)
        s = h.storage.read(c.id, h.actor)
        assert len([d for d in s.dispatches.values() if d["status"] == "RUNNING"]) == 1
        await finish(h, c, request=f"item-{i}")
    assert h.storage.read(c.id, h.actor).collet["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_concurrent_creation_and_intervention_have_one_receipt_head(runtime):
    h = runtime
    p, _ = await single(h)
    create = CollaborationOptions(request_id="same")
    a, b = await asyncio.gather(
        *(
            h.facade.create_product_collet(p.id, "goal", collaboration=create)
            for _ in range(2)
        )
    )
    assert a.id == b.id
    s = h.storage.read(a.id, h.actor)
    root = s.rollouts[0]["id"]
    results = await asyncio.gather(
        *(
            h.facade.interactive(
                root,
                f"change-{i}",
                json.dumps({"kind": "rollout", "objective": str(i)}),
            )
            for i in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(v, Conflict) for v in results) == 1
    s = h.storage.read(a.id, h.actor)
    assert len(s.heads()) == 1 and len(s.rollouts) == 2


@pytest.mark.asyncio
async def test_atomic_creation_rolls_back_on_stage_allocation_failure(
    runtime, monkeypatch
):
    h = runtime
    p = await h.facade.create_product_profile(
        "rollback",
        "",
        collaboration=inline(
            'multi_rollout(single(candidates=["bot-a"]),max_rollout_num=3)'
        ),
    )
    before = counts(h)

    def fail(*args):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(h.storage, "_allocate_stage", fail)
    with pytest.raises(RuntimeError):
        await h.facade.create_product_collet(p.id, "goal")
    assert counts(h) == before


@pytest.mark.asyncio
async def test_lineage_corruption_is_not_read_repaired(runtime):
    h = runtime
    _, c = await single(h)
    with h.storage.transaction(write=True) as session:
        session.query(ColletRolloutRow).filter_by(collet_id=c.id).update(
            {"root_rollout_id": 999999}
        )
    with pytest.raises(Invalid):
        await h.facade.query_collet_rollout(c.id, False)


@pytest.mark.asyncio
async def test_template_record_update_has_no_permission_gate(runtime):
    h = runtime
    admin = CollaborationTemplateAdmin(h.dsl.templates)
    with h.storage.transaction() as session:
        row = (
            h.storage.query(session, CollaborationTemplateRow)
            .order_by(CollaborationTemplateRow.id)
            .first()
        )
        assert row is not None and row.status == "ONLINE"
        record_id, revision = row.id, row.revision
    result = await admin.update_record(
        record_id,
        revision,
        CollaborationTemplatePatch(description="maintenance note"),
    )
    assert (result.template_record_id, result.revision) == (record_id, revision + 1)
    with h.storage.transaction() as session:
        updated = session.get(CollaborationTemplateRow, record_id)
        assert updated.description == "maintenance note"
        assert updated.revision == revision + 1
        assert updated.modifier == "system:collaboration-template-api"
        before_dsl = updated.dsl
        before_digest = updated.definition_digest
    with pytest.raises(Conflict):
        await admin.update_record(
            record_id,
            revision,
            CollaborationTemplatePatch(description="stale write"),
        )
    with pytest.raises(Invalid):
        await admin.update_record(
            record_id,
            revision + 1,
            CollaborationTemplatePatch(dsl="not-context-collab-dsl"),
        )
    with h.storage.transaction() as session:
        unchanged = session.get(CollaborationTemplateRow, record_id)
        assert unchanged.revision == revision + 1
        assert unchanged.dsl == before_dsl
        assert unchanged.definition_digest == before_digest


@pytest.mark.asyncio
async def test_public_selection_accepts_modes_not_templates(runtime):
    h = runtime
    for selected in (
        {
            "kind": "template",
            "origin": "product_custom",
            "template_id": "relay_central",
            "template_version": "1",
            "parameters": {},
        },
        {
            "kind": "template",
            "origin": "system",
            "template_id": "workflow",
            "template_version": "2",
            "parameters": {},
        },
    ):
        with pytest.raises(Invalid, match="standard mode or DSL"):
            CollaborationOptions(selected, "todo")
    profile = await h.facade.create_product_profile(
        "standard-react",
        "",
        collaboration=options("relay_central", {"max_rollout_num": 1}),
    )
    state = h.storage.read(
        (await h.facade.create_product_collet(profile.id, "goal")).id, h.actor
    )
    assert state.snapshot["definition"]["collaboration"]["mode"] == "CollabModeReact"


@pytest.mark.asyncio
async def test_dynamic_precise_intervention_discards_old_next_plan(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "dynamic",
        "",
        collaboration=options("relay_distributed", {"max_rollout_num": 1}),
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(
        h,
        c,
        event="propose_next",
        body={
            "mode": "single",
            "participants": ["bot-b"],
            "objective": "obsolete next",
            "acceptance": ["tested"],
        },
        request="old-next",
    )
    await finish(h, c, request="old-first-done")
    await h.dsl.worker.drive(c.id, h.actor)
    s = h.storage.read(c.id, h.actor)
    first = s.stages[0]
    await h.facade.interactive(
        s.rollouts[0]["id"],
        "refine",
        json.dumps(
            {
                "kind": "stage",
                "stage_rollout_id": first["id"],
                "objective": "revised first",
            }
        ),
    )
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(
        h,
        c,
        event="propose_next",
        body={
            "mode": "single",
            "objective": "new next via search",
            "acceptance": ["tested"],
        },
        request="new-next",
    )
    await finish(h, c, request="new-first-done")
    await h.dsl.worker.drive(c.id, h.actor)
    s = h.storage.read(c.id, h.actor)
    assert len(s.stages) == 3 and s.stages[1]["status"] == "SUPERSEDED"
    assert any(
        call[0] == "select" and call[2]["objective"] == "new next via search"
        for call in h.host.calls
    )
    assert (
        s.tasks[s.stages[2]["active_task_id"]]["spec"]["objective"]
        == "new next via search"
    )


@pytest.mark.asyncio
async def test_deadline_cancels_active_routes_and_report_is_late(runtime, monkeypatch):
    h = runtime
    _, c = await single(h)
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    d = next(iter(state.dispatches.values()))
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime import (
        interpreter,
    )

    monkeypatch.setattr(
        interpreter.time, "time", lambda: state.snapshot["deadline"] + 1
    )
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    assert state.collet["stopped"] and state.collet["status"] == "FAILED"
    assert next(iter(state.dispatches.values()))["status"] == "CANCELLED"
    with actor_context_scope(ActorContext(PrincipalRef("bot", "bot-a"), "signed")):
        result = await h.dsl.task_command(
            c.id,
            "too-late",
            d["task_id"],
            d["dispatch_id"],
            "report_final",
            {"artifacts": [{"artifact_id": "late"}]},
        )
    assert result["late"]


@pytest.mark.asyncio
async def test_multi_root_heads_keep_root_order_across_successors(runtime):
    h = runtime
    _, c = await single(
        h, source='multi_rollout(single(candidates=["bot-a"]),max_rollout_num=3)'
    )
    roots = h.storage.read(c.id, h.actor).rollouts
    a, b, d = [r["id"] for r in roots]

    async def redo(identity, key):
        await h.facade.interactive(
            identity, key, json.dumps({"kind": "rollout", "objective": key})
        )
        return (
            next(
                r["id"]
                for r in h.storage.read(c.id, h.actor).heads()
                if r["root_rollout_id"] == a
            )
            if identity != d
            else None
        )

    a1 = await redo(a, "a1")
    a2 = await redo(a1, "a2")
    await redo(d, "c1")
    result = await h.facade.query_collet_rollout(c.id, False)
    values = [r.rollout_id for r in result]
    heads = h.storage.read(c.id, h.actor).heads()
    assert values[0] == a2 and values[1] == b
    assert [r["id"] for r in heads] == values
    assert [r["root_rollout_id"] for r in heads] == [a, b, d]
    assert [r["generation"] for r in heads] == [2, 0, 1]
    assert len(await h.facade.query_collet_rollout(c.id)) == 6


@pytest.mark.asyncio
async def test_legacy_profile_override_routes_by_collet_engine_and_retains_profile(
    runtime,
):
    h = runtime
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ProductProfileRow,
    )
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.profile_config_yaml import (
        encode_config,
    )
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
        default_composition,
    )

    stages = """stages:
  - name: implement
    candidates: [{type: bot, uuid: bot-a}]
    depends_on: []
    acceptance: {condition: tested}
"""
    config = encode_config(default_composition(), stages)
    with h.storage.transaction(write=True) as session:
        row = ProductProfileRow(
            **h.storage.axes(),
            name="legacy",
            description="",
            config=config,
            status="ONLINE",
        )
        session.add(row)
        session.flush()
        identity = row.id
    c = await h.facade.create_product_collet(
        identity, "goal", collaboration=options("workflow", {"max_rollout_num": 1})
    )
    assert await h.dsl.handles("collet", c.id) and not await h.dsl.handles(
        "profile", identity
    )
    await h.dsl.worker.drive(c.id, h.actor)
    await finish(h, c)
    assert len(await h.facade.query_collet_rollout(c.id, False)) == 1
    with h.storage.transaction() as session:
        row = session.query(ProductProfileRow).filter_by(id=identity).one()
        assert row.execution_engine is None and row.config == config


def test_draft_cas_edit_and_product_template_listing_are_scoped(runtime):
    h = runtime
    value = CollaborationTemplate(
        "custom",
        "1",
        "product_custom",
        "todo",
        'single(candidates=["bot-a"])',
        {"parameters": {}},
    )
    identity = h.dsl.templates.register(value, h.actor)
    replacement = replace(value, dsl='single(candidates=["bot-b"])')
    h.dsl.templates.update_draft(identity, 1, replacement, h.actor)
    with pytest.raises(Conflict):
        h.dsl.templates.update_draft(identity, 1, value, h.actor)
    h.dsl.templates.set_status(
        identity, 2, "ONLINE", h.actor, sample_parameters={}, sample_bindings={}
    )
    with pytest.raises(Conflict):
        h.dsl.templates.update_draft(identity, 3, value, h.actor)
    rows = h.dsl.templates.list_for_product("todo", h.actor)
    assert (
        len(rows) == 5
        and next(r for r in rows if r["id"] == identity)["definition"]["dsl"]
        == replacement.dsl
    )
    other = h.dsl.templates.list_for_product("other-product", h.actor)
    assert len(other) == 4
    assert all(row["definition"]["origin"] == "system" for row in other)


@pytest.mark.asyncio
async def test_template_admin_create_is_validated_idempotent_and_conflict_guards(
    runtime,
):
    h = runtime
    admin = CollaborationTemplateAdmin(h.dsl.templates)
    definition = CollaborationTemplateCreate(
        template_key="custom-admin",
        template_version="1",
        owner_product_key="todo",
        name="Custom admin template",
        description="Created through the trusted maintenance API.",
        dsl='single(candidates=["bot-a"])',
        parameter_schema={"parameters": {}},
        required_capabilities=(),
    )

    created = await admin.create_record(definition)
    replay = await admin.create_record(definition)
    conflict = replace(definition, dsl='single(candidates=["different-bot"])')

    assert created.created is True
    assert created.revision == 1
    assert replay.created is False
    assert replay.template_record_id == created.template_record_id
    assert replay.revision == created.revision
    assert replay.definition_digest == created.definition_digest
    with pytest.raises(Conflict):
        await admin.create_record(conflict)
    rows = h.dsl.templates.list_for_product("todo", h.actor)
    row = next(r for r in rows if r["id"] == created.template_record_id)
    assert row["status"] == "DRAFT"
    assert row["revision"] == 1

    invalid = replace(definition, parameter_schema={"parameters": {"bad": {}}})
    with pytest.raises(Invalid):
        await admin.create_record(invalid)


@pytest.mark.asyncio
async def test_tenant_scope_and_legacy_reader_reject_dsl_rows(runtime):
    h = runtime
    _, c = await single(h)
    from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabNotFoundError,
    )

    with avernet_tenant_scope("other-tenant"):
        assert not await h.dsl.handles("collet", c.id)
        with pytest.raises(ContextCollabNotFoundError):
            h.storage.read(c.id, h.actor)
    from agentclaw.community.core.task.context_collab.l6_products.persistence.runtime_relational_codec import (
        profile_from_row,
    )
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ProductProfileRow,
    )

    with h.storage.transaction() as session:
        row = session.query(ProductProfileRow).filter_by(id=c.product_profile_id).one()
        with pytest.raises(Invalid):
            profile_from_row(row)


@pytest.mark.asyncio
async def test_group_retry_waits_for_unknown_member_cancellation(runtime):
    h = runtime
    p = await h.facade.create_product_profile(
        "group-retry",
        "",
        collaboration=options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 2, "max_participants": 2},
        ),
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    await h.dsl.worker.drive(c.id, h.actor)
    d = next(iter(h.storage.read(c.id, h.actor).dispatches.values()))
    await finish(
        h,
        c,
        event="report_error",
        body={"error_type": "failed"},
        request="group-failure",
    )
    h.host.fail = "cancel"
    with pytest.raises(RuntimeError):
        await h.dsl.worker.drive(c.id, h.actor)
    h.host.fail = None
    await h.dsl.worker.drive(c.id, h.actor)
    assert len([c for c in h.host.calls if c[0] == "dispatch"]) == 2
    original = h.host.execute

    async def reconcile(kind, key, payload, actor):
        if kind == "reconcile":
            return {"confirmed": True}
        return await original(kind, key, payload, actor)

    h.host.execute = reconcile
    assert await h.dsl.worker.reconcile_cancel(
        c.id, d["dispatch_id"], "bot-a", h.actor
    ) == {"resolved": True}
    await h.dsl.worker.drive(c.id, h.actor)
    assert len([c for c in h.host.calls if c[0] == "dispatch"]) == 4
    assert len(h.storage.read(c.id, h.actor).tasks) == 1


@pytest.mark.asyncio
async def test_nested_stage_body_and_open_parallel_composites_execute(runtime):
    h = runtime
    workflow = {
        "stages": [
            {
                "name": "nested",
                "candidates": ["bot-a"],
                "depends_on": [],
                "acceptance": ["tested"],
            }
        ]
    }
    p = await h.facade.create_product_profile(
        "nested",
        "",
        collaboration=inline(
            'swarm(planner="static_dag",stages=$bindings.workflow,stage_body=sequence(single(candidates=["bot-a"]),single(candidates=["bot-b"])))',
            {"workflow": workflow},
        ),
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    for i in range(2):
        await h.dsl.worker.drive(c.id, h.actor)
        await finish(h, c, request=f"nested-{i}")
    assert h.storage.read(c.id, h.actor).collet["status"] == "SUCCEEDED"
    p = await h.facade.create_product_profile(
        "open-parallel",
        "",
        collaboration=inline(
            "open(min_participants=2,max_participants=2) --> parallel(single(),group())"
        ),
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    await h.dsl.worker.drive(c.id, h.actor)
    assert len(h.storage.read(c.id, h.actor).tasks) == 3
    for i in range(3):
        await finish(h, c, request=f"parallel-{i}")
    assert h.storage.read(c.id, h.actor).collet["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_unknown_recruitment_reconciles_original_result_without_reposting(
    runtime,
):
    h = runtime
    _, c = await single(
        h, source="open(min_participants=1,max_participants=1) --> single()"
    )
    h.host.fail = "recruit"
    with pytest.raises(RuntimeError):
        await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    key = next(k for k, v in state.invocations.items() if v.get("op"))
    operation_id = state.invocations[key]["op"]["id"]
    h.host.fail = None
    original = h.host.execute

    async def reconcile(kind, identity, payload, actor):
        if kind == "reconcile":
            assert identity == operation_id
            return {"resolved": True, "result": {"participants": ["bot-a"]}}
        return await original(kind, identity, payload, actor)

    h.host.execute = reconcile
    assert await h.dsl.worker.reconcile_operation(c.id, key, h.actor) == {
        "resolved": True
    }
    await h.dsl.worker.drive(c.id, h.actor)
    assert len([call for call in h.host.calls if call[0] == "recruit"]) == 1
    assert len(h.storage.read(c.id, h.actor).tasks) == 1
