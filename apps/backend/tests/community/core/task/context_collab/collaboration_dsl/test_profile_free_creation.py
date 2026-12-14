"""Explicit modes admit without Profile rows or mode-prediction Bot IO."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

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
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ProductProfileRow,
    ColletRow,
    EventRow,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
)
from .fixtures import install_candidate_hook, TEST_BINDING, inline


WORKFLOW = {
    "workflow": {
        "stages": [
            {
                "name": "build",
                "candidates": ["bot-a"],
                "depends_on": [],
                "acceptance": ["tested"],
            }
        ]
    }
}
MODES = [
    ("CollabModeReact", {}, {}),
    ("CollabModeHandOff", {}, {}),
    ("CollabModeWorkflow", {}, WORKFLOW),
    (
        "CollabModeOpen",
        {
            "discussion_mode": "single",
            "min_participants": 1,
            "max_participants": 2,
        },
        {},
    ),
]


def selected(
    mode="CollabModeReact",
    parameters=None,
    *,
    bindings=None,
    request_id=None,
    product_key=None,
):
    return CollaborationOptions(
        {"kind": "standard_mode", "mode": mode, "parameters": parameters or {}},
        product_key,
        bindings,
        request_id,
    )


def row_counts(h):
    with h.storage.transaction() as session:
        return tuple(
            h.storage.query(session, model).count()
            for model in (ProductProfileRow, ColletRow)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,parameters,bindings", MODES)
async def test_explicit_modes_create_no_profile_and_default_to_one_root(
    runtime, mode, parameters, bindings
):
    h = runtime
    options = selected(mode, parameters, bindings=bindings)
    collet = await h.facade.create_product_collet(
        None, "deliver evidence", collaboration=options
    )
    assert collet.product_profile_id is None
    assert collet.execution_engine == "collaboration_dsl_v1"
    assert row_counts(h) == (0, 1)
    state = h.storage.read(collet.id, h.actor)
    assert state.snapshot["base_profile_id"] is None
    assert state.snapshot["base_profile_digest"] is None
    assert state.snapshot["base_profile_schema"] is None
    assert state.snapshot["selection_source"] == "collet"
    assert state.snapshot["definition"]["product_key"] == "agent_collaboration"
    assert len(await h.facade.query_collet_rollout(collet.id, False)) == 1
    assert options.selection["parameters"] == parameters  # Caller input is immutable.
    h.facade._candidate_skills.notify.assert_not_awaited()
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.host.calls  # A real DSL execution, not just a successful response.


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,bindings",
    [
        ("CollabModeReact", {}),
        ("CollabModeHandOff", {}),
        ("CollabModeWorkflow", WORKFLOW),
    ],
)
async def test_supplied_root_budget_wins_over_default(runtime, mode, bindings):
    collet = await runtime.facade.create_product_collet(
        None,
        "two candidates",
        collaboration=selected(mode, {"max_rollout_num": 2}, bindings=bindings),
    )
    assert len(await runtime.facade.query_collet_rollout(collet.id, False)) == 2
    assert row_counts(runtime) == (0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_profile", [False, True])
async def test_explicit_mode_bypasses_platform_auto_predictor_but_keeps_candidate_scope(
    runtime, with_profile
):
    h = runtime
    install_candidate_hook(h)
    predictor = SimpleNamespace(
        predict=AsyncMock(side_effect=AssertionError("must not predict"))
    )
    auto = PlatformAutoService(h.dsl, predictor)
    h.facade._platform_auto = auto
    profile_id = None
    if with_profile:
        profile = await h.facade.create_product_profile(
            "todo-base",
            "",
            collaboration=inline('swarm(planner="agent",stage_mode="single")'),
        )
        profile_id = profile.id
    try:
        collet = await h.facade.create_product_collet(
            profile_id,
            "known mode",
            mode="platform_auto",
            collaboration=selected("CollabModeHandOff"),
            candidate_scope_binding=TEST_BINDING,
        )
        await auto.drain()
        predictor.predict.assert_not_awaited()
        assert not auto._tasks
        assert collet.execution_engine == "collaboration_dsl_v1"
        assert collet.status != "PENDING_MODE"
        state = h.storage.read(collet.id, h.actor)
        assert state.snapshot["candidate_scope_binding"] == TEST_BINDING.to_dict()
        assert len(state.heads()) == 1
        assert h.candidate_hook.calls
        assert row_counts(h) == (int(with_profile), 1)
    finally:
        await auto.shutdown()


@pytest.mark.asyncio
async def test_explicit_mode_needs_no_predictor_service_installed(runtime):
    install_candidate_hook(runtime)
    assert runtime.facade._platform_auto is None
    collet = await runtime.facade.create_product_collet(
        None,
        "explicit",
        mode="platform_auto",
        collaboration=selected(),
        candidate_scope_binding=TEST_BINDING,
    )
    assert collet.execution_engine == "collaboration_dsl_v1"


@pytest.mark.asyncio
async def test_profile_inheritance_is_unchanged_but_explicit_mode_defaults_to_one(
    runtime,
):
    h = runtime
    profile = await h.facade.create_product_profile(
        "frozen-default",
        "",
        collaboration=replace(selected(), product_key="todo"),
    )
    inherited = await h.facade.create_product_collet(
        profile.id, "inherit frozen definition"
    )
    explicit = await h.facade.create_product_collet(
        profile.id, "explicit default", collaboration=selected()
    )
    assert len(await h.facade.query_collet_rollout(inherited.id, False)) == 5
    assert len(await h.facade.query_collet_rollout(explicit.id, False)) == 1
    assert (
        await h.facade.create_product_profile("frozen-default", "")
    ).definition == profile.definition


@pytest.mark.asyncio
async def test_profile_free_receipt_replays_before_mutable_admission_and_conflicts_on_changes(
    runtime,
):
    h = runtime
    options = selected(request_id="create-once", product_key="my-product")
    collet = await h.facade.create_product_collet(None, "goal", collaboration=options)
    original_settings = h.dsl.settings
    h.dsl.settings = None
    replay = await h.facade.create_product_collet(None, "goal", collaboration=options)
    assert replay.id == collet.id
    assert row_counts(h) == (0, 1)
    changes = [
        ("changed goal", options),
        (
            "goal",
            selected(
                "CollabModeHandOff", request_id="create-once", product_key="my-product"
            ),
        ),
        ("goal", replace(options, product_key="different-product")),
        (
            "goal",
            selected(
                parameters={"max_rollout_num": 2},
                request_id="create-once",
                product_key="my-product",
            ),
        ),
    ]
    for content, changed in changes:
        with pytest.raises(Conflict):
            await h.facade.create_product_collet(None, content, collaboration=changed)
    h.dsl.settings = original_settings
    with actor_context_scope(
        ActorContext(PrincipalRef("human", "another-caller"), "test")
    ):
        separate = await h.facade.create_product_collet(
            None, "goal", collaboration=options
        )
        assert separate.id != collet.id
    assert row_counts(h) == (0, 2)


@pytest.mark.asyncio
async def test_concurrent_profile_free_replay_materializes_one_collet(runtime):
    h = runtime
    options = selected(request_id="same-concurrent-request")
    collets = await asyncio.gather(
        *(
            h.facade.create_product_collet(None, "goal", collaboration=options)
            for _ in range(4)
        )
    )
    assert len({collet.id for collet in collets}) == 1
    assert row_counts(h) == (0, 1)
    with h.storage.transaction() as session:
        receipts = (
            h.storage.query(session, EventRow)
            .filter_by(event_kind="collaboration_dsl.create_receipt")
            .all()
        )
        assert len(receipts) == 1
        assert json.loads(receipts[0].payload)["collet_id"] == collets[0].id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        None,
        CollaborationOptions(request_id="receipt-only"),
        inline('single(candidates=["bot-a"])'),
    ],
)
async def test_profile_free_requires_a_standard_mode(runtime, options):
    with pytest.raises(Invalid):
        await runtime.facade.create_product_collet(None, "goal", collaboration=options)
    assert row_counts(runtime) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parameters",
    [
        {"max_rollout_num": 0},
        {"max_rollout_num": True},
        {"max_rollout_num": 11},
        {"unknown": 1},
    ],
)
async def test_invalid_explicit_mode_fails_before_business_writes(runtime, parameters):
    with pytest.raises(Invalid):
        await runtime.facade.create_product_collet(
            None, "goal", collaboration=selected(parameters=parameters)
        )
    assert row_counts(runtime) == (0, 0)


@pytest.mark.asyncio
async def test_profile_free_authorization_host_and_candidate_fail_closed(runtime):
    h = runtime
    h.host.fail = "require"
    with pytest.raises(RuntimeError):
        await h.facade.create_product_collet(None, "goal", collaboration=selected())
    h.host.fail = None
    denied = Mock(spec=ProductRuntimeAuthorization)
    denied.check.side_effect = Forbidden("caller not authorized")
    with patch.object(h.storage, "authorization", denied), pytest.raises(Forbidden):
        await h.facade.create_product_collet(None, "goal", collaboration=selected())
    denied.check.assert_called_once()
    with pytest.raises(Invalid):
        await h.facade.create_product_collet(
            None, "goal", collaboration=selected(), mode="platform_auto"
        )
    install_candidate_hook(h)
    h.candidate_hook.error = Forbidden("scope no longer accessible")
    with pytest.raises(Forbidden):
        await h.facade.create_product_collet(
            None,
            "goal",
            collaboration=selected(),
            mode="platform_auto",
            candidate_scope_binding=TEST_BINDING,
        )
    assert row_counts(h) == (0, 0)
