"""Consumer ↔ opt-in host contracts. No claim of a live provider implementation."""

import pytest

from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)
from agentclaw.community.core.task.context_collab.collaboration import CollaborationHost
from tests.community.core.task.context_collab.collaboration_dsl import (
    fixtures as collaboration_fixtures,
)
from tests.community.core.task.context_collab.collaboration_dsl.fixtures import (
    inline,
    options,
)


runtime = collaboration_fixtures.runtime


def bind(world, h):
    world.injector.binder.bind(CollaborationHost, to=h.host)
    world.injector.binder.bind(DslProductRuntime, to=h.dsl)
    world.injector.binder.bind(ProductProfileServiceProtocol, to=h.facade)
    world.injector.binder.bind(CollaborationWorker, to=h.dsl.worker)


@pytest.mark.asyncio
async def test_consumer_dispatch_uses_frozen_payload_and_real_route(world, runtime):
    h = runtime
    bind(world, h)
    service = world.get(ProductProfileServiceProtocol)
    p = await service.create_product_profile(
        "contract", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    c = await service.create_product_collet(p.id, "goal")
    assert await world.get(CollaborationWorker).run_once() == 1
    calls = world.get(CollaborationHost).calls
    assert [c[0] for c in calls] == ["dispatch"]
    payload = calls[0][2]
    assert payload["handoff"]["attempt_id"] in payload["instruction"]
    assert payload["handoff"]["task_id"] in payload["instruction"]
    assert len(payload["handoff"]["operations"]) == 3
    state = h.storage.read(c.id, h.actor)
    d = next(iter(state.dispatches.values()))
    assert d["members"]["bot-a"]["route"]["session_id"] == calls[0][1]


@pytest.mark.asyncio
async def test_consumer_recruit_group_and_per_member_delivery(world, runtime):
    h = runtime
    bind(world, h)
    service = world.get(ProductProfileServiceProtocol)
    p = await service.create_product_profile(
        "group-contract",
        "",
        collaboration=options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 2, "max_participants": 2},
        ),
    )
    c = await service.create_product_collet(p.id, "goal")
    await world.get(CollaborationWorker).run_once()
    calls = world.get(CollaborationHost).calls
    assert [c[0] for c in calls] == ["recruit", "group", "dispatch", "dispatch"]
    assert calls[1][2]["participants"] == ["bot-a", "bot-b"]
    assert calls[2][2]["group"] == calls[3][2]["group"]
    assert calls[2][1] != calls[3][1]
    assert len(h.storage.read(c.id, h.actor).tasks) == 1


@pytest.mark.asyncio
async def test_consumer_propagates_unknown_delivery_and_does_not_resend(world, runtime):
    h = runtime
    bind(world, h)
    service = world.get(ProductProfileServiceProtocol)
    p = await service.create_product_profile(
        "failure-contract", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    c = await service.create_product_collet(p.id, "goal")
    world.get(CollaborationHost).fail = "dispatch"
    with pytest.raises(RuntimeError):
        await world.get(CollaborationWorker).run_once()
    assert len(world.get(CollaborationHost).calls) == 1
    world.get(CollaborationHost).fail = None
    assert await world.get(CollaborationWorker).run_once() == 0
    calls = world.get(CollaborationHost).calls
    assert [kind for kind, *_ in calls] == ["dispatch", "reconcile"]
    assert calls[1][1] == calls[0][1]  # original operation; no second dispatch
    assert h.storage.read(c.id, h.actor).collet["status"] == "BLOCKED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope_kind,outside", [("public", False), ("allowlist", False), ("allowlist", True)]
)
async def test_consumer_uses_candidate_hook_and_never_widens_allowlist(
    world, runtime, scope_kind, outside
):
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabValidationError,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        CandidateScopePolicy,
    )
    from agentclaw.community.core.task.context_collab.collaboration import (
        CandidateScope,
        CollaborationCandidateScopeHook,
    )
    from tests.community.core.task.context_collab.collaboration_dsl.fixtures import (
        install_candidate_hook,
        TEST_BINDING,
    )

    h = runtime
    install_candidate_hook(h)
    h.candidate_hook.scope = (
        CandidateScope(scope_kind, ("bot-b",) if outside else ("bot-a",))
        if scope_kind == "allowlist"
        else CandidateScope("public")
    )
    world.injector.binder.bind(CollaborationCandidateScopeHook, to=h.candidate_hook)
    h.dsl.candidate_scopes = h.dsl.worker.candidate_scopes = CandidateScopePolicy(
        {TEST_BINDING.hook: world.get(CollaborationCandidateScopeHook)}
    )
    bind(world, h)
    service = world.get(ProductProfileServiceProtocol)
    p = await service.create_product_profile(
        "hook-contract", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    c = await service.create_product_collet(
        p.id, "goal", candidate_scope_binding=TEST_BINDING
    )
    hook = world.get(CollaborationCandidateScopeHook)
    assert hook.calls  # Admission goes through the declared outbound seam.
    if outside:
        with pytest.raises(
            ContextCollabValidationError, match="outside the candidate scope"
        ):
            await world.get(CollaborationWorker).run_once()
        assert not world.get(CollaborationHost).calls
    else:
        await world.get(CollaborationWorker).run_once()
        call = world.get(CollaborationHost).calls[-1]
        assert call[0] == "dispatch"
        assert call[2]["candidate_scope"] == hook.scope.to_dict()
        assert h.storage.read(c.id, h.actor).dispatches
    assert len(hook.calls) >= 2
    assert all(
        reference == TEST_BINDING.reference and context == h.actor.actor.to_dict()
        for reference, context in hook.calls
    )


@pytest.mark.asyncio
async def test_candidate_hook_failure_is_not_public_discovery(world, runtime):
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        CandidateScopePolicy,
    )
    from agentclaw.community.core.task.context_collab.collaboration import (
        CollaborationCandidateScopeHook,
    )
    from tests.community.core.task.context_collab.collaboration_dsl.fixtures import (
        install_candidate_hook,
        TEST_BINDING,
    )

    h = runtime
    install_candidate_hook(h)
    world.injector.binder.bind(CollaborationCandidateScopeHook, to=h.candidate_hook)
    h.dsl.candidate_scopes = h.dsl.worker.candidate_scopes = CandidateScopePolicy(
        {TEST_BINDING.hook: world.get(CollaborationCandidateScopeHook)}
    )
    bind(world, h)
    service = world.get(ProductProfileServiceProtocol)
    p = await service.create_product_profile(
        "hook-failure", "", collaboration=inline("single()")
    )
    h.candidate_hook.error = RuntimeError("unavailable candidate lookup")
    with pytest.raises(RuntimeError, match="candidate lookup"):
        await service.create_product_collet(
            p.id, "goal", candidate_scope_binding=TEST_BINDING
        )
    assert world.get(CollaborationCandidateScopeHook).calls
    assert not world.get(CollaborationHost).requirements
    assert not world.get(CollaborationHost).calls
