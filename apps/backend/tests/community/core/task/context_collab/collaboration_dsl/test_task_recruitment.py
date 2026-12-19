"""Task-only creation, live scope preflight and persisted first-worker identity."""

import asyncio
import json
from dataclasses import replace

import pytest

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    TASK_BUSINESS_CANDIDATE_HOOK,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.task_recruitment import (
    TaskAdmission,
    task_admission_scope,
)
from .fixtures import CandidateHook, options


BINDING = CandidateScopeBinding(TASK_BUSINESS_CANDIDATE_HOOK, "entry:1")
INTENT = TaskAdmission("entry:1", "product-runtime-ingress", {"bot_name": "B"}, BINDING.hook)
OPTIONS = replace(
    options("relay_distributed", {"max_rollout_num": 1}, "task-1"),
    product_key="agent_collaboration",
    bindings={},
)


@pytest.fixture
def duty(runtime):
    hook = CandidateHook()
    hook.scope = CandidateScope("allowlist", ("a:1", "b:1", "c:1"))
    hook.resolve_target = lambda ref, selector, scope: selector.get("bot_id", "b:1")
    policy = CandidateScopePolicy({BINDING.hook: hook})
    runtime.dsl.candidate_scopes = runtime.dsl.worker.candidate_scopes = policy
    runtime.duty = hook
    return runtime


async def create(h, intent=INTENT, opts=OPTIONS, content="goal"):
    with task_admission_scope(intent):
        return await h.dsl.create_collet(
            None, content, opts, candidate_scope_binding=BINDING
        )


@pytest.mark.asyncio
async def test_replay_does_not_reinterpret_original_selector(duty):
    h = duty
    result = await create(h)
    snapshot = h.storage.read(result.id, h.actor).snapshot
    assert snapshot["task_recruitment"]["initial_target_uuid"] == "b:1"
    assert snapshot["candidate_scope_binding"] == BINDING.to_dict()
    h.duty.error = Invalid("unavailable")
    assert (await create(h)).id == result.id
    for change in [
        dict(content="other"),
        dict(intent=replace(INTENT, selector={"bot_id": "b:1"})),
    ]:
        with pytest.raises(Conflict):
            await create(h, **change)
    with pytest.raises(Conflict):
        await h.dsl.create_collet(None, "goal", OPTIONS)


@pytest.mark.asyncio
async def test_concurrent_task_and_normal_creation(duty):
    h = duty
    a, b, c = await asyncio.gather(
        create(h),
        create(h),
        h.dsl.create_collet(None, "goal", replace(OPTIONS, request_id="ordinary")),
    )
    assert a.id == b.id != c.id
    assert "task_recruitment" not in h.storage.read(c.id, h.actor).snapshot


@pytest.mark.asyncio
async def test_reject_reserved_scope_without_verified_request(duty):
    with pytest.raises(Invalid):
        await duty.dsl.create_collet(
            None, "goal", OPTIONS, candidate_scope_binding=BINDING
        )
    with pytest.raises(Invalid):
        await create(duty, replace(INTENT, caller="other"))
    with pytest.raises(Invalid):
        await create(duty, replace(INTENT, initiator="other:1"))
    with pytest.raises(Invalid):
        await create(duty, replace(INTENT, selector={"bot_id": "d:1"}))
    with pytest.raises(Invalid):
        await create(duty, opts=options())
    duty.duty.scope = CandidateScope("public")
    with pytest.raises(Invalid):
        await create(duty)


@pytest.mark.asyncio
async def test_no_selector_does_not_freeze_target(duty):
    result = await create(duty, replace(INTENT, selector=None))
    record = duty.storage.read(result.id, duty.actor).snapshot["task_recruitment"]
    assert "initial_target_uuid" not in record


@pytest.mark.asyncio
async def test_task_revision_is_bounded_across_fresh_reads(duty):
    h = duty
    h.host.results["recruit"] = {"participants": ["b:1"]}
    result = await create(h)
    await h.dsl.worker.drive(result.id, h.actor)
    state = h.storage.read(result.id, h.actor)
    root = state.heads()[0]["id"]
    with pytest.raises(Invalid, match="whole rollout"):
        await h.facade.interactive(
            root, "whole", json.dumps({"kind": "rollout", "objective": "retry"})
        )
    revise = json.dumps(
        {
            "kind": "stage",
            "stage_rollout_id": state.stages[0]["id"],
            "objective": "inspect remaining evidence",
        }
    )
    await h.facade.interactive(root, "one", revise)
    await h.facade.interactive(root, "one", revise)
    with pytest.raises(Invalid, match="exhausted"):
        await h.facade.interactive(root, "two", revise)


@pytest.mark.asyncio
async def test_target_only_uses_live_space_without_granting_repository_access(duty):
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
        INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
    )
    h = duty
    name = INITIATOR_BOT_SPACE_CANDIDATE_HOOK
    h.dsl.candidate_scopes.hooks[name] = h.duty
    with task_admission_scope(replace(INTENT, hook=name)):
        c = await h.dsl.create_collet(
            None, "goal", OPTIONS, candidate_scope_binding=CandidateScopeBinding(name, "entry:1")
        )
    frozen = h.storage.read(c.id, h.actor).snapshot["task_recruitment"]
    assert frozen["initial_target_uuid"] == "b:1"
    assert "worker_skills" not in frozen and "scenario" not in frozen
    with pytest.raises(Conflict):
        await create(h)
