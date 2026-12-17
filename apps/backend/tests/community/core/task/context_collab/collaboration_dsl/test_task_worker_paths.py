"""Only explicitly admitted task HandOffs may load the standard repository kits."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff import (
    HandoffSkillBindings,
    SkillBinding,
)
from agentclaw.community.core.skill_center.services.runtime_layout_probe import (
    RuntimeLayoutProbeStatus,
)
from agentclaw.community.core.skills_pool.models import (
    MappingProjectionStatus,
    MappingVerificationResult,
)
from .fixtures import CandidateHook
from .host_fixtures import production as production, report, upload
from .test_production_host import active
from .test_task_recruitment import BINDING, create

DEFAULT = {
    "read_dependencies": "context-collab-task-context",
    "plan_next": "context-collab-relay-next",
    "report_final": "context-collab-task-report",
    "report_error": "context-collab-task-report",
}


@pytest.fixture
def task_host(production):
    h = production
    hook = CandidateHook()
    hook.scope = CandidateScope("allowlist", ("bot-a", "bot-b"))
    hook.resolve_target = lambda *_: "bot-a"
    h.dsl.candidate_scopes.hooks[BINDING.hook] = hook
    h.dsl.settings = replace(
        h.settings,
        skills=HandoffSkillBindings(
            tuple(SkillBinding(op, name) for op, name in DEFAULT.items())
        ),
    )
    h.asset = h.reader.active_capabilities.return_value.skills[0]
    h.reader.active_capabilities.return_value = SimpleNamespace(skills=())
    return h


@pytest.mark.asyncio
async def test_uninstalled_standard_operations_create_recruit_dispatch(task_host):
    h = task_host
    h.mappings.probe.return_value.status = RuntimeLayoutProbeStatus.NOT_CAPABLE
    h.mappings.probe.return_value.evidence = {"reason": "pool_ready_marker_absent"}
    unrelated = replace(h.asset, name="unrelated-business-skill")
    h.reader.active_capabilities.return_value = SimpleNamespace(skills=(unrelated,))
    c = await create(h)
    await h.dsl.worker.drive(c.id, h.actor)
    assert len(h.providers.sent) == 1
    message = h.providers.sent[0]["message"]
    for op, name in DEFAULT.items():
        assert op in message
        base = "/home/admin/.openclaw/workspace/"
        suffix = "/skills-repo/infra/task-context-collab/" + name + "/SKILL.md"
        assert message.index(base + "skills-pool" + suffix) < message.index(
            base + "skills" + suffix
        )
    assert "不得声称上报成功" in message
    assert "拒绝" in message and "按需" in message and "阻塞" in message
    assert "不扫描仓库" in message
    assert "context-collab-task-entry" not in message
    assert h.mappings.probe.await_count >= 3
    h.mappings.verify_mappings.assert_not_awaited()
    assert h.storage.read(c.id, h.actor).collet["status"] != "SUCCEEDED"
    d = active(h, c)
    artifact = await upload(h, c, d, "bot-a")
    assert (
        await report(
            h,
            c,
            d,
            "bot-a",
            "propose_next",
            {
                "mode": "single",
                "participants": ["bot-b"],
                "objective": "补齐证据",
                "acceptance": ["提供来源"],
            },
            "next",
        )
    )["accepted"]
    await report(h, c, d, "bot-a", "report_final", {"artifacts": [artifact]})
    await h.dsl.worker.drive(c.id, h.actor)
    assert set(active(h, c)["members"]) == {"bot-b"}
    second = h.providers.sent[1]["message"]
    assert "第 2/" in second and "已激活时使用唯一有效的同名绑定" in second
    for name in set(DEFAULT.values()):
        assert second.count("/" + name + "/SKILL.md") == 2


@pytest.mark.asyncio
async def test_only_current_snapshot_with_explicit_worker_grant_allows_lookup(task_host):
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker_skills import (
        worker_skill_scope,
    )

    h = task_host
    await create(h)
    bindings = h.dsl.settings.skills.for_task(True)
    for snapshot in (
        None,
        {"version": 2},
        {"version": 1, "scenario": "task", "worker_skills": "openclaw-repo@1"},
        {"version": 3, "worker_skills": "openclaw-repo@1"},
    ):
        with (
            worker_skill_scope(snapshot),
            pytest.raises(Invalid, match="unambiguous active"),
        ):
            h.candidates.check_skills("bot-a", bindings)
    assert "skills-pool" not in h.host.bridge_instruction(
        {"operations": bindings, "relay_grant": {"relay_stage": 1}}
    )


@pytest.mark.asyncio
async def test_partial_install_keeps_verified_active_skill_and_denies_revocation(
    task_host,
):
    h = task_host
    asset = replace(h.asset, name=DEFAULT["read_dependencies"])
    h.reader.active_capabilities.return_value = SimpleNamespace(skills=(asset,))
    c = await create(h)
    assert h.mappings.verify_mappings.await_args.kwargs["mappings"]
    await h.dsl.worker.drive(c.id, h.actor, limit=1)
    h.reader.active_capabilities.side_effect = PermissionError("revoked")
    with pytest.raises(PermissionError):
        await h.dsl.worker.drive(c.id, h.actor)
    assert not h.providers.sent


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["custom", "exact", "conflict", "denied", "degraded"])
async def test_path_never_supersedes_explicit_contract_or_denial(task_host, case):
    h = task_host
    first, *others = h.dsl.settings.skills.bindings
    if case in {"custom", "exact"}:
        first = (
            replace(first, skill_name="custom-reader")
            if case == "custom"
            else replace(first, skill_ref="center://test/reader", skill_version="1")
        )
        h.dsl.settings = replace(
            h.settings, skills=HandoffSkillBindings((first, *others))
        )
    elif case == "conflict":
        asset = replace(h.asset, name=first.skill_name)
        h.reader.active_capabilities.return_value = SimpleNamespace(
            skills=(asset, replace(asset, skill_id=10))
        )
    elif case == "denied":
        h.reader.active_capabilities.side_effect = PermissionError("denied")
    else:
        h.reader.active_capabilities.return_value = SimpleNamespace(
            skills=(replace(h.asset, name=first.skill_name),)
        )
        h.mappings.verify_mappings.return_value = MappingVerificationResult(
            False, MappingProjectionStatus.DEGRADED
        )
    with pytest.raises(PermissionError if case == "denied" else Invalid):
        await create(h)
    assert not h.providers.sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [RuntimeLayoutProbeStatus.INVALID, RuntimeLayoutProbeStatus.TRANSIENT_ERROR,
     RuntimeLayoutProbeStatus.NOT_CAPABLE],
)
async def test_repository_only_does_not_mask_failed_probe(task_host, status):
    task_host.mappings.probe.return_value.status = status
    task_host.mappings.probe.return_value.evidence = {"reason": "current_runtime_not_bound"}
    with pytest.raises(Invalid, match="runtime probe failed"):
        await create(task_host)
    assert not task_host.providers.sent
