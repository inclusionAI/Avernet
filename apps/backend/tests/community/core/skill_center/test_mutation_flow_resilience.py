"""Resilience and observability tests for MutationProjectionFlow and legacy MCP routes."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.adapters.http.dependencies import RequestContext
from agentclaw.community.adapters.http.skill_center.schemas import AddMCPRequest
from agentclaw.community.adapters.http.skill_center.skillsets_mcp_routes import (
    add_mcp_to_skill_set,
    remove_mcp_from_skill_set,
)
from agentclaw.community.core.repository.capability_desired_state_types import (
    CapabilityDesiredState,
    DesiredStateMutation,
)
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilitySnapshot,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ProjectionScope,
    RuntimeProjectionResult,
    RuntimeProjectionStatus,
)
from agentclaw.community.core.skill_center.runtime_resolver import (
    RuntimeNameConflictError,
)
from agentclaw.community.core.skill_center.services._mutation_flow import (
    MutationProjectionFlow,
    mcp_claim_scope,
    mcp_release_scope,
)
from agentclaw.community.core.skill_center.services.bot_runtime_projector import (
    BotRuntimeProjector,
)
from agentclaw.community.core.skill_center.services.runtime_projections.per_domain import (
    PerDomainRuntimeProjection,
)
from agentclaw.community.core.skill_center.version_resolution_contract import (
    SkillVersionResolutionError,
)
from agentclaw.community.core.skills_pool.models import RegisteredSkillAsset


def _duplicate_local_skills() -> tuple[RegisteredSkillAsset, ...]:
    return (
        RegisteredSkillAsset(
            skill_id=101,
            name="dup-skill",
            git_path="local:///workspace/skills-local/dup-a",
            mcp_dependencies=("mcp.from-skill",),
        ),
        RegisteredSkillAsset(
            skill_id=102,
            name="dup-skill",
            git_path="local:///workspace/skills-local/dup-b",
            mcp_dependencies=(),
        ),
    )


class _DuplicateSkillProjectorHarness:
    """Real BotRuntimeProjector + PerDomainRuntimeProjection with duplicate Skills."""

    def __init__(self, installed_mcps: frozenset[str]) -> None:
        self.bot = {
            "id": 7,
            "bot_id": "bot-dup",
            "entity_id": "owner-1",
            "owner_id": "owner-1",
            "entity_type": "staff",
            "active_engine": "openclaw",
            "status": "ACTIVE",
        }
        self.installed_mcps = installed_mcps
        self.project_mcps_calls: list[dict] = []
        self.skill_delivery = SimpleNamespace(deliver=AsyncMock())
        self.passport = MagicMock()
        self.passport.query_passport_clis.return_value = []
        self.passport.query_agent_passport.return_value = {"mcps": [], "clis": []}
        self.passport.update_passport = MagicMock()

        per_domain = PerDomainRuntimeProjection(skill_delivery=self.skill_delivery)
        registry = SimpleNamespace(for_engine=lambda _engine: per_domain)

        harness = self

        class _SkillSetService:
            def collect_bot_active_mcps(self, **_kwargs):
                return []

            async def project_mcps(self, *, claimed, released, declared):
                harness.project_mcps_calls.append(
                    {
                        "claimed": frozenset(claimed),
                        "released": frozenset(released),
                        "declared": set(declared),
                    }
                )
                return True

        class _Reader:
            def active_capabilities(self, **kwargs):
                return BotCapabilitySnapshot(
                    bot_id=kwargs["bot_id"],
                    owner_id=kwargs["owner_id"],
                    skills=_duplicate_local_skills(),
                    installed_mcp_server_codes=harness.installed_mcps,
                )

            def active_skill_assets(self, **_kwargs):
                return list(_duplicate_local_skills())

        self.projector = BotRuntimeProjector(
            factory=SimpleNamespace(create=lambda **_kwargs: _SkillSetService()),
            bot_repo=SimpleNamespace(get_by_id_and_owner=lambda _b, _o: self.bot),
            repository=SimpleNamespace(list_installed_mcps=lambda **_k: set(self.installed_mcps)),
            reader=_Reader(),
            registry=registry,
            passport=self.passport,
            caller_identity_repo=SimpleNamespace(list_draft_call_types=lambda *_a: {}),
        )


class _RepoStub:
    def commit_capability_mutation(self, *, mutation, **_kwargs):
        return mutation()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope_fn", "installed_mcps", "expected_declared"),
    [
        (mcp_claim_scope, frozenset({"mcp.added"}), {"mcp.added", "mcp.from-skill"}),
        (mcp_release_scope, frozenset(), {"mcp.from-skill"}),
    ],
)
async def test_pure_mcp_mutation_converges_and_updates_passport_despite_duplicate_local_skills(
    scope_fn,
    installed_mcps: frozenset[str],
    expected_declared: set[str],
) -> None:
    harness = _DuplicateSkillProjectorHarness(installed_mcps=installed_mcps)
    flow = MutationProjectionFlow(
        repository=_RepoStub(),
        runtime=harness.projector,
        recovery=MagicMock(),
    )

    result = await flow.apply(
        bot=harness.bot,
        bot_id="bot-dup",
        engine_type="openclaw",
        scope_from_result=scope_fn,
        mutation=lambda: DesiredStateMutation(
            item={"server_code": "mcp.added"},
            changed=True,
            previous_state=CapabilityDesiredState(set(), {}, {}),
            mcp_codes=frozenset({"mcp.added"}),
        ),
    )

    assert result["runtime_projection"]["status"] == "CONVERGED"
    assert len(harness.project_mcps_calls) == 1
    assert harness.project_mcps_calls[0]["declared"] == expected_declared
    harness.skill_delivery.deliver.assert_not_awaited()
    harness.passport.update_passport.assert_called_once()
    passport_scope = harness.passport.update_passport.call_args.kwargs["resource_scope"]
    assert set(passport_scope["mcp_codes"]) == expected_declared


@pytest.mark.asyncio
async def test_skill_scoped_mutation_logs_and_returns_conflict_code_instead_of_unavailable(
    caplog,
) -> None:
    harness = _DuplicateSkillProjectorHarness(installed_mcps=frozenset())
    recovery = MagicMock()
    flow = MutationProjectionFlow(
        repository=_RepoStub(),
        runtime=harness.projector,
        recovery=recovery,
    )
    caplog.set_level(logging.WARNING)

    result = await flow.apply(
        bot=harness.bot,
        bot_id="bot-dup",
        engine_type="openclaw",
        scope=ProjectionScope(skills=True),
        mutation=lambda: DesiredStateMutation(
            item={"id": "set-1"},
            changed=True,
            previous_state=CapabilityDesiredState(set(), {}, {}),
        ),
    )

    projection = result["runtime_projection"]
    assert projection["status"] == "DEGRADED"
    assert projection["issues"][0]["code"] == "SKILL_RUNTIME_NAME_CONFLICT"
    assert projection["issues"][0]["retryable"] is False
    assert projection["issues"][0]["code"] != "RUNTIME_SNAPSHOT_UNAVAILABLE"
    recovery.ensure.assert_not_called()

    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "stage=snapshot_before failed" in msg
        and "bot_id=bot-dup" in msg
        and "error_type=RuntimeNameConflictError" in msg
        for msg in messages
    )
    assert any(
        "stage=resolve_plan failed" in msg
        and "bot_id=bot-dup" in msg
        and "error_type=RuntimeNameConflictError" in msg
        for msg in messages
    )


@pytest.mark.asyncio
async def test_corrective_mutation_resolving_pre_snapshot_conflict_applies_post_commit_plan(
    caplog,
) -> None:
    """Removing a conflicting Skill must not be blocked by the stale pre-snapshot error."""
    resolved_skill = RegisteredSkillAsset(
        skill_id=101,
        name="dup-skill",
        git_path="local:///workspace/skills-local/dup-a",
        mcp_dependencies=(),
    )
    current_skills: list[RegisteredSkillAsset] = list(_duplicate_local_skills())
    harness = _DuplicateSkillProjectorHarness(installed_mcps=frozenset())
    harness.skill_delivery.deliver = AsyncMock(
        return_value=RuntimeProjectionResult.converged(
            components={"skills": RuntimeProjectionStatus.CONVERGED}
        )
    )

    class _MutableReader:
        def active_capabilities(self, **kwargs):
            return BotCapabilitySnapshot(
                bot_id=kwargs["bot_id"],
                owner_id=kwargs["owner_id"],
                skills=tuple(current_skills),
                installed_mcp_server_codes=frozenset(),
            )

        def active_skill_assets(self, **_kwargs):
            return list(current_skills)

    harness.projector._reader = _MutableReader()
    recovery = MagicMock()
    flow = MutationProjectionFlow(
        repository=_RepoStub(),
        runtime=harness.projector,
        recovery=recovery,
    )
    caplog.set_level(logging.WARNING)

    def remove_conflicting_skill() -> DesiredStateMutation:
        current_skills[:] = [resolved_skill]
        return DesiredStateMutation(
            item={"id": "102"},
            changed=True,
            previous_state=CapabilityDesiredState(set(), {}, {}),
        )

    result = await flow.apply(
        bot=harness.bot,
        bot_id="bot-dup",
        engine_type="openclaw",
        scope=ProjectionScope(skills=True),
        mutation=remove_conflicting_skill,
    )

    assert result["runtime_projection"]["status"] == "CONVERGED"
    harness.skill_delivery.deliver.assert_awaited_once()
    delivered_plan = harness.skill_delivery.deliver.call_args.kwargs["plan"]
    assert [m.link_name for m in delivered_plan.projection.skill_mappings] == ["dup-skill"]
    recovery.ensure.assert_not_called()
    assert any(
        "stage=snapshot_before failed" in record.getMessage()
        and "error_type=RuntimeNameConflictError" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_corrective_mutation_retains_desktop_recovery_when_apply_is_pending() -> None:
    """When a corrective mutation fixes the conflict but delivery is pending, recovery stays scheduled."""
    resolved_skill = RegisteredSkillAsset(
        skill_id=101,
        name="dup-skill",
        git_path="local:///workspace/skills-local/dup-a",
        mcp_dependencies=(),
    )
    current_skills: list[RegisteredSkillAsset] = list(_duplicate_local_skills())
    harness = _DuplicateSkillProjectorHarness(installed_mcps=frozenset())
    harness.skill_delivery.deliver = AsyncMock(
        return_value=RuntimeProjectionResult.pending(
            code="DESKTOP_DEVICE_OFFLINE",
            reason="Desktop 设备当前离线",
        )
    )

    class _MutableReader:
        def active_capabilities(self, **kwargs):
            return BotCapabilitySnapshot(
                bot_id=kwargs["bot_id"],
                owner_id=kwargs["owner_id"],
                skills=tuple(current_skills),
                installed_mcp_server_codes=frozenset(),
            )

        def active_skill_assets(self, **_kwargs):
            return list(current_skills)

    harness.projector._reader = _MutableReader()
    recovery = MagicMock()
    flow = MutationProjectionFlow(
        repository=_RepoStub(),
        runtime=harness.projector,
        recovery=recovery,
    )

    def remove_conflicting_skill() -> DesiredStateMutation:
        current_skills[:] = [resolved_skill]
        return DesiredStateMutation(
            item={"id": "102"},
            changed=True,
            previous_state=CapabilityDesiredState(set(), {}, {}),
        )

    result = await flow.apply(
        bot=harness.bot,
        bot_id="bot-dup",
        engine_type="openclaw",
        scope=ProjectionScope(skills=True),
        mutation=remove_conflicting_skill,
    )

    assert result["runtime_projection"]["status"] == "PENDING"
    assert result["runtime_projection"]["issues"][0]["code"] == "DESKTOP_DEVICE_OFFLINE"
    harness.skill_delivery.deliver.assert_awaited_once()
    recovery.ensure.assert_called_once_with(owner_id="owner-1", bot_id="bot-dup")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (RuntimeNameConflictError("dup"), "SKILL_RUNTIME_NAME_CONFLICT"),
        (SkillVersionResolutionError("no published version"), "SKILL_VERSION_RESOLUTION_FAILED"),
        (ValueError("invalid ac_skill.name"), "RUNTIME_PLAN_INVALID"),
    ],
)
async def test_resolve_plan_domain_errors_are_logged_and_classified_as_degraded(
    caplog,
    error: Exception,
    expected_code: str,
) -> None:
    runtime = SimpleNamespace(
        snapshot_skill_mappings=AsyncMock(return_value=()),
        resolve_plan=MagicMock(side_effect=error),
        apply_plan=AsyncMock(),
    )
    flow = MutationProjectionFlow(
        repository=_RepoStub(),
        runtime=runtime,
        recovery=MagicMock(),
    )
    caplog.set_level(logging.WARNING)

    result = await flow.apply(
        bot={"owner_id": "owner-1", "status": "ACTIVE"},
        bot_id="bot-1",
        engine_type="openclaw",
        scope=ProjectionScope(skills=True),
        mutation=lambda: DesiredStateMutation(
            item={"id": "set-1"},
            changed=True,
            previous_state=CapabilityDesiredState(set(), {}, {}),
        ),
    )

    issue = result["runtime_projection"]["issues"][0]
    assert result["runtime_projection"]["status"] == "DEGRADED"
    assert issue["code"] == expected_code
    assert issue["retryable"] is False
    assert any(
        "stage=resolve_plan failed" in rec.getMessage()
        and "bot_id=bot-1" in rec.getMessage()
        and f"error_type={type(error).__name__}" in rec.getMessage()
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_legacy_skillsets_mcp_routes_surface_runtime_projection_compatibly(
    monkeypatch,
) -> None:
    degraded_projection = RuntimeProjectionResult.pending(
        code="PASSPORT_RUNTIME_UNAVAILABLE",
        reason="MCP 授权配置尚未完成同步",
    ).to_dict()
    converged_projection = RuntimeProjectionResult.converged(
        components={"mcp": RuntimeProjectionStatus.CONVERGED}
    ).to_dict()

    control_plane = MagicMock()
    control_plane.add_mcp = AsyncMock(
        return_value={"server_code": "mcp.demo", "runtime_projection": degraded_projection}
    )
    control_plane.remove_mcp = AsyncMock(
        return_value={"server_code": "mcp.demo", "runtime_projection": converged_projection}
    )

    monkeypatch.setattr(
        "agentclaw.community.adapters.http.skill_center.skillsets_mcp_routes._get_skill_set_path_params",
        lambda *_args, **_kwargs: ("owner-1", "bot-1", "openclaw", "openclaw", "staff", False),
    )

    add_fn = getattr(add_mcp_to_skill_set, "__wrapped__", add_mcp_to_skill_set)
    remove_fn = getattr(remove_mcp_from_skill_set, "__wrapped__", remove_mcp_from_skill_set)

    add_resp = await add_fn(
        skill_set_id="10",
        request=AddMCPRequest(server_code="mcp.demo"),
        entity_id="owner-1",
        entity_type="staff",
        bot_id="bot-1",
        engine_type="openclaw",
        ctx=RequestContext(user_id="owner-1"),
        bot_repo=MagicMock(),
        skill_set_service_factory=MagicMock(),
        control_plane=control_plane,
    )
    assert add_resp.success is True
    assert add_resp.server_code == "mcp.demo"
    assert add_resp.sync_error == "MCP 授权配置尚未完成同步"
    assert add_resp.runtime_projection == degraded_projection

    remove_resp = await remove_fn(
        skill_set_id="10",
        server_code="mcp.demo",
        entity_id="owner-1",
        entity_type="staff",
        bot_id="bot-1",
        engine_type="openclaw",
        ctx=RequestContext(user_id="owner-1"),
        bot_repo=MagicMock(),
        skill_set_service_factory=MagicMock(),
        control_plane=control_plane,
    )
    assert remove_resp.success is True
    assert remove_resp.message == "MCP server removed from skill set successfully"
    assert remove_resp.runtime_projection == converged_projection
