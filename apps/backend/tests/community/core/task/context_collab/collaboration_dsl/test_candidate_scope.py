"""The engine enforces business-neutral candidate hooks across every execution path."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRow,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)
from .fixtures import inline, install_candidate_hook, options, finish, TEST_BINDING


@pytest.fixture
def scoped(runtime):
    install_candidate_hook(runtime)
    return runtime


async def pending(h, *, binding=TEST_BINDING, request_id="todo-1"):
    profile = await h.facade.create_product_profile(
        "delegated-space",
        "",
        collaboration=inline('swarm(planner="agent", stage_mode="single")'),
    )
    predictor = SimpleNamespace(predict=AsyncMock())
    auto = PlatformAutoService(h.dsl, predictor)
    identity, _ = auto.repository.create(
        profile.id, "goal", h.actor, request_id, binding
    )
    return auto, profile, identity


async def admit(h, template="relay_central", parameters=None):
    auto, profile, identity = await pending(h)
    work = auto.repository.claim(identity, datetime.now(timezone.utc))
    selection = {
        "schema": "context-collab/mode-prediction@2",
        "mode": "CollabModeReact"
        if template == "relay_central"
        else "CollabModeHandOff",
        "parameters": parameters or {},
    }
    assert auto.repository.decide(identity, work[2]["fence"], selection, h.actor, "")
    return await h.dsl.create_collet(
        profile.id,
        "goal",
        options(template, parameters),
        _pending=(identity, work[2]["fence"]),
    )


def move_bot(h, bot="bot-a"):
    h.candidate_hook.scope = CandidateScope(
        "allowlist", tuple(v for v in h.candidate_hook.scope.bot_ids if v != bot)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "template,parameters,kinds",
    [
        ("relay_central", {"max_rollout_num": 1}, {"plan", "dispatch"}),
        ("relay_distributed", {"max_rollout_num": 1}, {"recruit", "dispatch"}),
        (
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 2, "max_participants": 2},
            {"recruit", "group", "dispatch"},
        ),
    ],
)
async def test_scope_is_frozen_and_forwarded_to_every_host_operation(
    scoped, template, parameters, kinds
):
    h = scoped
    c = await admit(h, template, parameters)
    assert (
        h.storage.read(c.id, h.actor).snapshot["candidate_scope_binding"]
        == TEST_BINDING.to_dict()
    )
    await h.dsl.worker.drive(c.id, h.actor)
    assert {call[0] for call in h.host.calls} == kinds
    assert all(
        call[2]["candidate_scope"] == h.candidate_hook.scope.to_dict()
        for call in h.host.calls
        if call[0] in {"plan", "select", "recruit", "group", "dispatch"}
    )
    assert all(
        requirement[4] == h.candidate_hook.scope for requirement in h.host.requirements
    )
    for kind, _, payload, _ in h.host.calls:
        if kind == "dispatch":
            assert "space_id" not in payload["handoff"]["execution_context"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selection",
    [
        {"participants": ["bot-a"]},
        {"candidates": ["bot-a"]},  # Even the direct one-candidate fast path.
        {"candidates": ["bot-a", "bot-b"]},
        {"participants": ["bot-b", "bot-a"], "mode": "group"},
    ],
)
async def test_planner_cannot_inject_out_of_scope_roster_or_candidates(
    scoped, selection
):
    h = scoped
    move_bot(h)
    h.host.results["plan"] = {
        "kind": "stage",
        "objective": "implement",
        "acceptance": ["tested"],
        "mode": "single",
        **selection,
    }
    c = await admit(
        h, parameters={"max_rollout_num": 1, "stage_mode": ["single", "group"]}
    )
    with pytest.raises(Invalid, match="outside the candidate scope"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert [call[0] for call in h.host.calls] == ["plan"]
    state = h.storage.read(c.id, h.actor)
    assert not state.tasks
    assert state.collet["status"] == "BLOCKED"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["select", "recruit"])
async def test_candidate_search_and_recruitment_responses_are_independently_checked(
    scoped, kind
):
    h = scoped
    move_bot(h)
    if kind == "select":
        h.host.results["plan"] = {
            "kind": "stage",
            "objective": "implement",
            "acceptance": ["tested"],
            "mode": "single",
            "candidates": ["bot-b", "bot-c"],
        }
        c = await admit(h, parameters={"max_rollout_num": 1})
    else:
        c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    h.host.results[kind] = {"participants": ["bot-a"]}
    with pytest.raises(Invalid, match="outside the candidate scope"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not any(call[0] == "dispatch" for call in h.host.calls)
    assert not h.storage.read(c.id, h.actor).tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
async def test_final_dispatch_rechecks_current_scope_including_whole_group(
    scoped, group
):
    h = scoped
    c = await admit(
        h,
        "open_discuss",
        {
            "discussion_mode": "group" if group else "single",
            "min_participants": 2 if group else 1,
            "max_participants": 2 if group else 1,
        },
    )
    # Complete recruitment (and shared-session creation), leaving dispatch RESERVED.
    await h.dsl.worker.drive(c.id, h.actor, limit=2 if group else 1)
    move_bot(h, "bot-b" if group else "bot-a")
    restarted = CollaborationWorker(
        h.storage, h.host, candidate_scopes=h.dsl.candidate_scopes
    )
    with pytest.raises(Invalid, match="outside the candidate scope"):
        await restarted.drive(c.id, h.actor)
    assert not any(call[0] == "dispatch" for call in h.host.calls)
    assert all(
        d["status"] == "RESERVED"
        for d in h.storage.read(c.id, h.actor).dispatches.values()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["participants", "candidates"])
async def test_distributed_next_worker_cannot_escape_scope(scoped, field):
    h = scoped
    c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    await h.dsl.worker.drive(c.id, h.actor)
    move_bot(h, "bot-b")
    state = h.storage.read(c.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    bot = next(iter(dispatch["members"]))
    with actor_context_scope(ActorContext(PrincipalRef("bot", bot), "signed-test")):
        with pytest.raises(Invalid, match="outside the candidate scope"):
            await h.dsl.task_command(
                c.id,
                "next",
                dispatch["task_id"],
                dispatch["dispatch_id"],
                "propose_next",
                {
                    "mode": "single",
                    "objective": "next",
                    "acceptance": ["tested"],
                    field: ["bot-b"],
                },
            )
    assert h.storage.read(c.id, h.actor).tasks[dispatch["task_id"]]["proposal"] is None


@pytest.mark.asyncio
async def test_explicit_product_participants_are_frozen_and_survive_restart(runtime):
    h = runtime
    scope = CandidateScope("allowlist", ("bot-a", "bot-b"))
    profile = await h.facade.create_product_profile(
        "product-explicit-candidates",
        "",
        collaboration=inline('swarm(planner="agent", stage_mode="single")'),
    )
    collet = await h.facade.create_product_collet(
        profile.id, "goal", candidate_scope=scope
    )
    state = h.storage.read(collet.id, h.actor)
    binding = state.snapshot["candidate_scope_binding"]
    assert binding["hook"] == "product_collet_candidates"
    assert binding["reference"]
    assert state.snapshot["explicit_candidate_scope"] == scope.to_dict()

    await h.dsl.worker.drive(collet.id, h.actor)
    assert all(
        call[2]["candidate_scope"] == scope.to_dict()
        for call in h.host.calls
        if call[0] in {"plan", "select", "recruit", "group", "dispatch"}
    )

    restarted = CollaborationWorker(
        h.storage, h.host, candidate_scopes=h.dsl.candidate_scopes
    )
    await restarted.drive(collet.id, h.actor)
    assert all(requirement[4] == scope for requirement in h.host.requirements)


@pytest.mark.asyncio
async def test_product_candidate_scope_rejects_empty_and_binding_conflict(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "product-invalid-candidates",
        "",
        collaboration=inline('swarm(planner="agent", stage_mode="single")'),
    )
    with pytest.raises(Invalid, match="candidate scope contains no eligible Bots"):
        await h.facade.create_product_collet(
            profile.id, "goal", candidate_scope=CandidateScope("allowlist")
        )
    with pytest.raises(
        Invalid, match="candidate scope and hook binding are mutually exclusive"
    ):
        await h.facade.create_product_collet(
            profile.id,
            "goal",
            candidate_scope=CandidateScope("allowlist", ("bot-a",)),
            candidate_scope_binding=TEST_BINDING,
        )
    assert not h.storage.pending(100)


@pytest.mark.asyncio
async def test_query_failure_or_missing_scope_support_never_expands_candidates(scoped):
    h = scoped
    c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    h.dsl.worker.candidate_scopes = CandidateScopePolicy({})
    with pytest.raises(Invalid, match="hook is not installed"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.host.calls
    h.dsl.worker.candidate_scopes = h.dsl.candidate_scopes
    h.candidate_hook.error = RuntimeError("candidate query failed")
    with pytest.raises(RuntimeError, match="candidate query failed"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.host.calls


@pytest.mark.asyncio
async def test_pending_retry_freezes_scope_and_replay_cannot_change_it(scoped):
    h = scoped
    auto, profile, identity = await pending(h)
    h.host.fail = "require"
    auto.predictor.predict.return_value = {
        "schema": "context-collab/mode-prediction@2",
        "mode": "CollabModeHandOff",
        "parameters": {},
    }
    with pytest.raises(RuntimeError):
        await auto.resolve(identity)
    with h.storage.transaction() as session:
        snapshot = json.loads(session.get(ColletRow, identity).execution_snapshot)
        assert snapshot["candidate_scope_binding"] == TEST_BINDING.to_dict()
        assert snapshot["selection"]["mode"] == "CollabModeHandOff"
    with pytest.raises(Conflict, match="request_id conflict"):
        auto.repository.create(
            profile.id,
            "goal",
            h.actor,
            "todo-1",
            CandidateScopeBinding(TEST_BINDING.hook, "another-task"),
        )
    h.host.fail = None
    restarted = PlatformAutoService(h.dsl, auto.predictor)
    await restarted.resolve(
        identity, recovery=True, now=datetime.now(timezone.utc) + timedelta(minutes=6)
    )
    assert (
        h.storage.read(identity, h.actor).snapshot["candidate_scope_binding"]
        == TEST_BINDING.to_dict()
    )
    assert all(
        call[2]["candidate_scope"] == h.candidate_hook.scope.to_dict()
        for call in h.host.calls
        if call[0] in {"plan", "select", "recruit", "group", "dispatch"}
    )
    auto.predictor.predict.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", [None, 0, True, "7", {}])
async def test_platform_auto_requires_explicit_valid_binding(scoped, binding):
    h = scoped
    profile = await h.facade.create_product_profile(
        "missing-space", "", collaboration=inline("single()")
    )
    auto = PlatformAutoService(h.dsl, SimpleNamespace(predict=AsyncMock()))
    with pytest.raises(Invalid, match="candidate scope binding"):
        await auto.create(profile.id, "goal", None, candidate_scope_binding=binding)
    auto.predictor.predict.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoked_business_access_stops_recovery_before_assistant_io(scoped):
    h = scoped
    auto, _, identity = await pending(h)
    h.candidate_hook.error = Forbidden("membership revoked")
    with pytest.raises(Forbidden, match="membership revoked"):
        await auto.resolve(
            identity,
            recovery=True,
            now=datetime.now(timezone.utc) + timedelta(minutes=6),
        )
    auto.predictor.predict.assert_not_awaited()
    assert not h.host.calls


@pytest.mark.asyncio
async def test_legacy_pending_without_scope_cannot_activate_globally(scoped):
    h = scoped
    auto, _, identity = await pending(h)
    with h.storage.transaction(write=True) as session:
        row = session.get(ColletRow, identity)
        snapshot = json.loads(row.execution_snapshot)
        snapshot.pop("candidate_scope_binding")
        row.execution_snapshot = json.dumps(snapshot)
    with pytest.raises(Invalid, match="candidate scope binding"):
        await auto.resolve(identity)
    auto.predictor.predict.assert_not_awaited()
    assert not h.host.calls


@pytest.mark.asyncio
async def test_cleanup_and_verified_reports_remain_possible_after_bot_moves(scoped):
    h = scoped
    c = await admit(
        h,
        "open_discuss",
        {
            "discussion_mode": "single",
            "min_participants": 1,
            "max_participants": 1,
        },
    )
    await h.dsl.worker.drive(c.id, h.actor)
    move_bot(h)
    await finish(h, c)
    assert h.storage.read(c.id, h.actor).collet["status"] == "SUCCEEDED"
    assert h.host.calls[-1][0] == "verify"
    assert "candidate_scope" not in h.host.calls[-1][2]


@pytest.mark.asyncio
async def test_legacy_active_delegation_without_scope_cannot_dispatch_globally(scoped):
    h = scoped
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.program import (
        digest,
    )

    c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    with h.storage.transaction(write=True) as session:
        row = session.get(ColletRow, c.id)
        snapshot = json.loads(row.execution_snapshot)
        snapshot.pop("candidate_scope_binding")
        snapshot.pop("snapshot_digest")
        snapshot["snapshot_digest"] = digest(snapshot)
        row.execution_snapshot = json.dumps(snapshot)
    with pytest.raises(Invalid, match="candidate scope binding"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.host.calls


@pytest.mark.asyncio
async def test_reconcile_cannot_reintroduce_out_of_scope_plan(scoped):
    h = scoped
    c = await admit(h, parameters={"max_rollout_num": 1})
    h.host.fail = "plan"
    with pytest.raises(RuntimeError):
        await h.dsl.worker.drive(c.id, h.actor)
    h.host.fail = None
    move_bot(h)
    h.host.results["reconcile"] = {
        "resolved": True,
        "result": {
            "kind": "stage",
            "objective": "next",
            "acceptance": ["tested"],
            "mode": "single",
            "participants": ["bot-a"],
        },
    }
    state = h.storage.read(c.id, h.actor)
    key = next(key for key, record in state.invocations.items() if record.get("op"))
    with pytest.raises(Invalid, match="outside the candidate scope"):
        await h.dsl.worker.reconcile_operation(c.id, key, h.actor)
    assert [call[0] for call in h.host.calls] == ["plan", "reconcile"]
    assert "candidate_scope" not in h.host.calls[-1][2]
    assert not h.storage.read(c.id, h.actor).tasks


@pytest.mark.asyncio
async def test_cancellation_uses_recorded_route_even_after_bot_moves(scoped):
    h = scoped
    c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    await h.dsl.worker.drive(c.id, h.actor)
    move_bot(h)
    root = h.storage.read(c.id, h.actor).rollouts[0]["id"]
    await h.facade.interactive(root, "stop-1", json.dumps({"kind": "stop"}))
    await h.dsl.worker.drive(c.id, h.actor)
    assert h.host.calls[-1][0] == "cancel"
    assert "candidate_scope" not in h.host.calls[-1][2]
    assert (
        next(iter(h.storage.read(c.id, h.actor).dispatches.values()))["status"]
        == "CANCELLED"
    )


@pytest.mark.asyncio
async def test_allowed_distributed_next_worker_and_retry_retain_scope(scoped):
    h = scoped
    c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    await h.dsl.worker.drive(c.id, h.actor)
    state = h.storage.read(c.id, h.actor)
    d = next(iter(state.dispatches.values()))
    with actor_context_scope(ActorContext(PrincipalRef("bot", "bot-a"), "signed-test")):
        result = await h.dsl.task_command(
            c.id,
            "next",
            d["task_id"],
            d["dispatch_id"],
            "propose_next",
            {
                "mode": "single",
                "objective": "next",
                "acceptance": ["tested"],
                "participants": ["bot-b"],
            },
        )
    assert result["accepted"]
    await finish(h, c)
    await h.dsl.worker.drive(c.id, h.actor)
    assert h.host.calls[-1][2]["bot"] == "bot-b"
    await finish(
        h, c, event="report_error", body={"error_type": "retryable"}, request="error-1"
    )
    await h.dsl.worker.drive(c.id, h.actor)
    assert h.host.calls[-1][2]["bot"] == "bot-b"
    assert "space_id" not in h.host.calls[-1][2]["handoff"]["execution_context"]
    assert all(
        call[2]["candidate_scope"] == h.candidate_hook.scope.to_dict()
        for call in h.host.calls
        if call[0] in {"plan", "select", "recruit", "group", "dispatch"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", [CandidateScope("allowlist"), None, {"kind": "public"}]
)
async def test_empty_or_invalid_hook_response_never_searches_publicly(scoped, value):
    h = scoped
    c = await admit(h, "relay_distributed", {"max_rollout_num": 1})
    h.candidate_hook.scope = value
    with pytest.raises(Invalid, match="no eligible Bots|invalid scope"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.host.calls
    assert not h.storage.read(c.id, h.actor).tasks


@pytest.mark.asyncio
async def test_public_discovery_is_explicit_and_legacy_public_snapshot_still_runs(
    runtime,
):
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.program import (
        digest,
    )

    h = runtime
    p = await h.facade.create_product_profile(
        "public", "", collaboration=inline("single()")
    )
    c = await h.facade.create_product_collet(p.id, "goal")
    # Legacy non-delegated snapshots predate hooks. They retain the public policy.
    with h.storage.transaction(write=True) as session:
        row = session.get(ColletRow, c.id)
        snapshot = json.loads(row.execution_snapshot)
        snapshot.pop("candidate_scope_binding")
        snapshot.pop("snapshot_digest")
        snapshot["snapshot_digest"] = digest(snapshot)
        row.execution_snapshot = json.dumps(snapshot)
    await h.dsl.worker.drive(c.id, h.actor)
    assert [call[0] for call in h.host.calls] == ["select", "dispatch"]
    assert all(
        call[2]["candidate_scope"] == {"kind": "public", "bot_ids": []}
        for call in h.host.calls
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("candidates", ['["bot-a"]', '["bot-a", "bot-b"]'])
async def test_static_dsl_candidates_cannot_bypass_allowlist(scoped, candidates):
    h = scoped
    p = await h.facade.create_product_profile(
        "static-scope", "", collaboration=inline(f"single(candidates={candidates})")
    )
    c = await h.facade.create_product_collet(
        p.id, "goal", candidate_scope_binding=TEST_BINDING
    )
    move_bot(h)
    with pytest.raises(Invalid, match="outside the candidate scope"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.host.calls


@pytest.mark.asyncio
async def test_binding_is_part_of_manual_creation_receipt(scoped):
    h = scoped
    p = await h.facade.create_product_profile(
        "receipt-scope", "", collaboration=inline("single()")
    )
    opts = inline("single()", request_id="one")
    c = await h.facade.create_product_collet(
        p.id, "goal", collaboration=opts, candidate_scope_binding=TEST_BINDING
    )
    replay = await h.facade.create_product_collet(
        p.id, "goal", collaboration=opts, candidate_scope_binding=TEST_BINDING
    )
    assert c.id == replay.id
    with pytest.raises(Conflict, match="request_id conflict"):
        await h.facade.create_product_collet(p.id, "goal", collaboration=opts)


@pytest.mark.asyncio
async def test_candidate_revoked_while_host_is_selecting_is_not_admitted(scoped):
    from unittest.mock import Mock
    from agentclaw.community.core.task.context_collab.collaboration import (
        CollaborationCandidateScopeHook,
    )

    h = scoped
    hook = Mock(spec=CollaborationCandidateScopeHook)
    hook.resolve.side_effect = [
        CandidateScope("allowlist", ("bot-a", "bot-b")),  # admission
        CandidateScope("allowlist", ("bot-a", "bot-b")),  # select request
        CandidateScope("allowlist", ("bot-b",)),  # select result
    ]
    h.dsl.candidate_scopes.hooks[TEST_BINDING.hook] = hook
    p = await h.facade.create_product_profile(
        "live-result", "", collaboration=inline("single()")
    )
    c = await h.facade.create_product_collet(
        p.id, "goal", candidate_scope_binding=TEST_BINDING
    )
    with pytest.raises(Invalid, match="outside the candidate scope"):
        await h.dsl.worker.drive(c.id, h.actor)
    assert [call[0] for call in h.host.calls] == ["select"]
    state = h.storage.read(c.id, h.actor)
    assert not state.tasks
    assert state.collet["status"] == "BLOCKED"
    assert hook.resolve.call_count == 3


@pytest.mark.parametrize(
    "kind,bot_ids",
    [
        ("all", ()),
        ("public", ("bot-a",)),
        ("allowlist", ("bot-a", "bot-a")),
        ("allowlist", ("",)),
        ("allowlist", ["bot-a"]),
    ],
)
def test_candidate_scope_values_reject_ambiguous_or_invalid_results(kind, bot_ids):
    with pytest.raises(ValueError, match="invalid collaboration candidate scope"):
        CandidateScope(kind, bot_ids)
