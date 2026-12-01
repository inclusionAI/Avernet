"""Behaviour contract for steady-state filesystem Skill delivery."""

from __future__ import annotations


import pytest

from agentclaw.community.core.devices.services.device_context import DeviceContext
from agentclaw.community.core.skill_center.canonical_center_store import (
    CanonicalCenterVersionIdentity,
)
from agentclaw.community.core.skill_center.center_content_distribution import (
    CenterContentPackage,
    CenterContentPendingPackage,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ResolvedSkillPlan,
    RuntimeProjectionStatus,
)
from agentclaw.community.core.skill_center.errors import SkillSetRuntimeReconcileError
from agentclaw.community.core.skill_center.services.runtime_layout_probe import (
    RuntimeLayoutProbeResult,
    RuntimeLayoutProbeStatus,
)
from agentclaw.community.core.skill_center.services.runtime_projections.legacy_center_restart import (
    LegacyCenterRestartCheck,
)
from agentclaw.community.core.skill_center.runtime_resolver import (
    RuntimeProjectionResolver,
)
from agentclaw.community.core.skill_center.services.runtime_projections.skill_runtime_delivery import (
    SkillRuntimeDelivery,
)
from agentclaw.community.core.skills_pool.models import (
    MappingApplyResult,
    MappingItemResult,
    MappingProjectionStatus,
    MappingPublishResult,
    MappingResultReason,
    MappingVerificationResult,
    PoolSkillMapping,
    RegisteredSkillAsset,
    SkillMappingSourceLayout,
)
from agentclaw.community.core.skills_pool.ports import LegacyMappingApplyRequired
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutScope,
    BotSkillLayoutState,
    SkillLayout,
    SkillLayoutPhase,
)


class _LegacyRuntimeService:
    def __init__(self) -> None:
        self.desired_skills: list[dict[str, str | None]] | None = None

    async def project_skills(
        self,
        *,
        desired_skills: list[dict[str, str | None]],
        effective_mcps: list[dict] | None = None,
    ) -> bool:
        assert effective_mcps is None
        self.desired_skills = desired_skills
        return True


class _UnusedPoolRuntime:
    async def probe(self, **_kwargs):
        raise AssertionError("Legacy Local-only delivery must not probe")

    async def publish_mappings(self, **_kwargs):
        raise AssertionError("Legacy Local-only delivery must not publish mappings")

    async def verify_mappings(self, **_kwargs):
        raise AssertionError("Legacy Local-only delivery must not verify mappings")

    async def apply_mappings(self, **_kwargs):
        raise LegacyMappingApplyRequired()


class _MissingLayoutRepository:
    def get(self, _scope):
        return None


class _DeviceContexts:
    def resolve_for_bot(self, bot_id: str, owner_id: str) -> DeviceContext:
        return DeviceContext(
            provider="baas",
            conn_info={"binding_id": 19},
            binding_id=19,
            bot_id=bot_id,
            user_id=owner_id,
            bot_type="desktop",
        )


class _CenterContent:
    def __init__(self) -> None:
        self.identities: list[CanonicalCenterVersionIdentity] = []

    def lookup(self, identity: CanonicalCenterVersionIdentity) -> CenterContentPackage:
        self.identities.append(identity)
        return CenterContentPendingPackage(identity)

    def prepare(self, identity: CanonicalCenterVersionIdentity) -> CenterContentPackage:
        raise AssertionError("foreground delivery must not prepare packages")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route_missing", "layout_status", "verified", "expects_restart"),
    [
        (True, RuntimeLayoutProbeStatus.READY, True, True),
        (False, RuntimeLayoutProbeStatus.READY, True, False),
        (True, RuntimeLayoutProbeStatus.INVALID, True, False),
        (True, RuntimeLayoutProbeStatus.READY, False, False),
    ],
)
async def test_legacy_center_restart_depends_on_verified_recovery(
    route_missing, layout_status, verified, expects_restart,
) -> None:
    class PersonalDeviceContexts:
        def resolve_for_bot(self, bot_id: str, owner_id: str) -> DeviceContext:
            return DeviceContext(
                provider="baas",
                conn_info={"binding_id": 19, "device_affinity": "fixture"},
                binding_id=19,
                bot_id=bot_id, user_id=owner_id, bot_type="personal",
            )

    class LegacyRuntime(_UnusedPoolRuntime):
        async def apply_mappings(self, **kwargs):
            self.apply_context = kwargs["context"]
            raise LegacyMappingApplyRequired(route_missing=route_missing)

        async def probe(self, **kwargs):
            if route_missing:
                assert kwargs["context"] is self.apply_context
            else:
                assert "context" not in kwargs
            return RuntimeLayoutProbeResult(
                status=layout_status,
                engine="openclaw",
                layout_contract_version="skills-pool-p3-v1",
                preparation_id=None,
                evidence={"mapping_contract_version": "skills-pool-mapping-v2"},
            )

    async def probe_release(conn_info):
        assert conn_info["device_affinity"] == "fixture"
        return {"status": "legacy"}, {"raw_version": "0.1.153"}

    delivery = SkillRuntimeDelivery(
        pool_runtime=LegacyRuntime(),
        pool_layouts=_MissingLayoutRepository(),
        device_contexts=PersonalDeviceContexts(),
        center_content=_CenterContent(),
        legacy_center_restart=LegacyCenterRestartCheck(
            verified_bindings=frozenset({19}) if verified else frozenset(),
            probe=probe_release,
        ),
    )
    plan = _plan(
        RegisteredSkillAsset(
            skill_id=9,
            name="writer",
            git_path="center://external-code",
            skill_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            sc_version_number="17",
        ),
        bot_type="personal",
    )
    factory = _Factory(_LegacyRuntimeService())
    if not expects_restart:
        with pytest.raises(SkillSetRuntimeReconcileError):
            await delivery.deliver(plan=plan, service_factory=factory)
        return

    result = await delivery.deliver(plan=plan, service_factory=factory)
    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.issues[0].code == "CENTER_RUNTIME_RESTART_REQUIRED"
    assert result.issues[0].suggested_action == "本次升级引入了 Skill Center 技能，请重启 Bot 一次"


class _RecordingPoolRuntime:
    def __init__(self, *, fallback: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fallback = fallback

    async def apply_mappings(self, **kwargs):
        self.calls.append(("apply", kwargs))
        if self.fallback:
            raise LegacyMappingApplyRequired()
        mappings = [*kwargs["mappings"]]
        retired = [*kwargs["retired_mappings"]]
        return MappingApplyResult(
            status=MappingProjectionStatus.CONVERGED,
            items=tuple(
                MappingItemResult(
                    target="",
                    source=None,
                    status=MappingProjectionStatus.CONVERGED,
                    mapping=mapping,
                )
                for mapping in mappings
            )
            + tuple(
                MappingItemResult(
                    target="",
                    source=None,
                    status=MappingProjectionStatus.CONVERGED,
                    action="RETIRE",
                    mapping=mapping,
                )
                for mapping in retired
                if mapping.link_name not in {item.link_name for item in mappings}
            ),
        )

    async def probe(self, **kwargs):
        self.calls.append(("probe", kwargs))
        return type("Probe", (), {"evidence": {}})()

    async def publish_mappings(self, **kwargs):
        self.calls.append(("publish", kwargs))
        return True

    async def verify_mappings(self, **kwargs):
        self.calls.append(("verify", kwargs))
        return True


class _LayoutRepository:
    def __init__(self, state: BotSkillLayoutState) -> None:
        self.state = state
        self.scopes: list[BotSkillLayoutScope] = []

    def get(self, scope: BotSkillLayoutScope):
        self.scopes.append(scope)
        return self.state


class _Factory:
    def __init__(self, service: _LegacyRuntimeService) -> None:
        self.service = service
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.service


def _plan(
    *assets: RegisteredSkillAsset,
    bot_type: str = "desktop",
) -> ResolvedSkillPlan:
    return ResolvedSkillPlan(
        bot_id="bot-1",
        owner_id="owner-1",
        bot={
            "env": "pre",
            "entity_id": "owner-1",
            "active_engine": "openclaw",
            "bot_type": bot_type,
        },
        engine="openclaw",
        projection=RuntimeProjectionResolver().resolve_skills(tuple(assets)),
    )


def _delivery(pool_runtime, pool_layouts, *, center_content=None):
    return SkillRuntimeDelivery(
        pool_runtime=pool_runtime,
        pool_layouts=pool_layouts,
        device_contexts=_DeviceContexts(),
        center_content=center_content or _CenterContent(),
    )


@pytest.mark.asyncio
async def test_desktop_center_delivery_attaches_only_desired_exact_packages() -> None:
    pool = _RecordingPoolRuntime()
    content = _CenterContent()
    asset = RegisteredSkillAsset(
        skill_id=9,
        name="writer",
        git_path="center://external-code",
        skill_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        sc_version_number="17",
    )

    result = await _delivery(
        pool, _MissingLayoutRepository(), center_content=content
    ).deliver(plan=_plan(asset), service_factory=_Factory(_LegacyRuntimeService()))

    assert result.status is RuntimeProjectionStatus.DEGRADED
    assert content.identities == [
        CanonicalCenterVersionIdentity(
            "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "17"
        )
    ]
    request = pool.calls[0][1]
    assert request["context"].binding_id == 19
    assert "bot_id" not in request and "user_id" not in request
    assert request["center_content"].to_wire() == {
        "contract_version": 1,
        "packages": [
            {
                "skill_uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "sc_version_number": "17",
                "state": "PENDING",
            }
        ],
    }
    assert result.issues[-1].code == "SKILL_MAPPING_RESULT_INVALID"


@pytest.mark.asyncio
async def test_desktop_center_requires_identity_bound_adapter_evidence() -> None:
    pool = _RecordingPoolRuntime()
    content = _CenterContent()
    asset = RegisteredSkillAsset(
        skill_id=9,
        name="writer",
        git_path="center://external-code",
        skill_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        sc_version_number="17",
    )
    mapping = RuntimeProjectionResolver().resolve_skills((asset,)).skill_mappings[0]

    async def apply(**kwargs):
        pool.calls.append(("apply", kwargs))
        return MappingApplyResult(
            status=MappingProjectionStatus.PENDING,
            items=(
                MappingItemResult(
                    target="",
                    source=None,
                    status=MappingProjectionStatus.PENDING,
                    code="CENTER_CONTENT_PACKAGE_PENDING",
                    retryable=True,
                    mapping=mapping,
                ),
            ),
            evidence={
                "center_content": {
                    "contract_version": 1,
                    "mode": "DOWNLOAD",
                    "ready": 0,
                    "pending": 1,
                    "unavailable": 0,
                    "packages": [
                        {
                            "skill_uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                            "sc_version_number": "17",
                            "status": "PENDING",
                        }
                    ],
                }
            },
        )

    pool.apply_mappings = apply
    result = await _delivery(
        pool, _MissingLayoutRepository(), center_content=content
    ).deliver(plan=_plan(asset), service_factory=_Factory(_LegacyRuntimeService()))

    assert result.status is RuntimeProjectionStatus.PENDING
    assert all(issue.code != "SKILL_MAPPING_RESULT_INVALID" for issue in result.issues)


@pytest.mark.asyncio
async def test_ready_content_evidence_allows_a_separate_mapping_failure() -> None:
    pool = _RecordingPoolRuntime()
    content = _CenterContent()
    asset = RegisteredSkillAsset(
        skill_id=9,
        name="writer",
        git_path="center://external-code",
        skill_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        sc_version_number="17",
    )
    mapping = RuntimeProjectionResolver().resolve_skills((asset,)).skill_mappings[0]

    async def apply(**kwargs):
        pool.calls.append(("apply", kwargs))
        return MappingApplyResult(
            status=MappingProjectionStatus.DEGRADED,
            items=(
                MappingItemResult(
                    target="/managed/active/writer",
                    source="/managed/center/uuid/17",
                    status=MappingProjectionStatus.DEGRADED,
                    code="UNMANAGED_ACTIVE_ENTRY_RETAINED",
                    retryable=False,
                    mapping=mapping,
                ),
            ),
            evidence={
                "center_content": {
                    "contract_version": 1,
                    "mode": "DOWNLOAD",
                    "ready": 1,
                    "pending": 0,
                    "unavailable": 0,
                    "packages": [
                        {
                            "skill_uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                            "sc_version_number": "17",
                            "status": "READY",
                        }
                    ],
                }
            },
        )

    pool.apply_mappings = apply
    result = await _delivery(
        pool, _MissingLayoutRepository(), center_content=content
    ).deliver(plan=_plan(asset), service_factory=_Factory(_LegacyRuntimeService()))

    assert result.status is RuntimeProjectionStatus.DEGRADED
    assert [issue.code for issue in result.issues] == [
        "UNMANAGED_ACTIVE_ENTRY_RETAINED"
    ]


@pytest.mark.asyncio
async def test_legacy_local_only_delivery_keeps_device_sync_request_and_result() -> (
    None
):
    service = _LegacyRuntimeService()
    asset = RegisteredSkillAsset(
        skill_id=7,
        name="local-skill",
        git_path="local:///home/admin/.openclaw/workspace/skills/skills-local/local-skill",
    )
    plan = _plan(asset)
    factory = _Factory(service)
    delivery = _delivery(_UnusedPoolRuntime(), _MissingLayoutRepository())

    result = await delivery.deliver(
        plan=plan, retired_mappings=(), service_factory=factory
    )

    assert result.status is RuntimeProjectionStatus.CONVERGED
    assert result.components == {"skills": RuntimeProjectionStatus.CONVERGED}
    assert service.desired_skills == [
        {
            "id": "7",
            "name": "local-skill",
            "git_path": asset.git_path,
            "skill_uuid": None,
            "sc_version_number": None,
        }
    ]
    assert len(factory.calls) == 1


@pytest.mark.asyncio
async def test_legacy_empty_delivery_keeps_device_sync_cleanup_route() -> None:
    service = _LegacyRuntimeService()
    delivery = _delivery(_UnusedPoolRuntime(), _MissingLayoutRepository())

    result = await delivery.deliver(plan=_plan(), service_factory=_Factory(service))

    assert result.status is RuntimeProjectionStatus.CONVERGED
    assert service.desired_skills == []


@pytest.mark.asyncio
async def test_repo_delivery_uses_one_logical_apply_call() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime()
    asset = RegisteredSkillAsset(
        skill_id=8,
        name="repo-skill",
        git_path="git://team/repo-skill",
    )
    delivery = _delivery(pool, _MissingLayoutRepository())
    factory = _Factory(service)

    result = await delivery.deliver(
        plan=_plan(asset), service_factory=factory
    )

    assert result.status is RuntimeProjectionStatus.CONVERGED
    assert [name for name, _ in pool.calls] == ["apply"]
    for _, request in pool.calls:
        assert request["context"].bot_id == "bot-1"
        assert request["context"].user_id == "owner-1"
        assert request["source_layout"] is SkillMappingSourceLayout.LEGACY
        assert request["retired_mappings"] == []
    assert service.desired_skills is None
    assert factory.calls == []


@pytest.mark.asyncio
async def test_cutover_intermediate_state_refuses_steady_state_mapping_write() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime()
    scope = BotSkillLayoutScope(env="pre", entity_id="owner-1", bot_id="bot-1")
    layouts = _LayoutRepository(
        BotSkillLayoutState(
            scope=scope,
            active_layout=SkillLayout.LEGACY,
            target_layout=SkillLayout.POOL,
            phase=SkillLayoutPhase.POOL_ACTIVATING_PRE_CUTOVER,
            migration_generation="generation-1",
            persisted=True,
        )
    )
    asset = RegisteredSkillAsset(
        skill_id=7,
        name="local-skill",
        git_path="local:///home/admin/.openclaw/workspace/skills/skills-local/local-skill",
    )
    delivery = _delivery(pool, layouts)

    result = await delivery.deliver(
        plan=_plan(asset), service_factory=_Factory(service)
    )

    assert layouts.scopes == [scope]
    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.issues[0].code == "SKILLS_POOL_TRANSITION_OWNS_MAPPING"
    assert pool.calls == []
    assert service.desired_skills is None


@pytest.mark.asyncio
async def test_explicit_retirement_uses_mapping_route_for_empty_legacy_plan() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime()
    retired = PoolSkillMapping(
        corpus="local",
        relative_path="retired-skill",
        link_name="retired-skill",
    )
    delivery = _delivery(pool, _MissingLayoutRepository())

    await delivery.deliver(
        plan=_plan(),
        retired_mappings=(retired,),
        service_factory=_Factory(service),
    )

    assert [name for name, _ in pool.calls] == ["apply"]
    for _, request in pool.calls:
        assert request["mappings"] == []
        assert request["retired_mappings"] == [retired]
        assert request["source_layout"] is SkillMappingSourceLayout.LEGACY
    assert service.desired_skills is None


@pytest.mark.asyncio
async def test_verified_old_runtime_keeps_legacy_mapping_route() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime(fallback=True)
    asset = RegisteredSkillAsset(
        skill_id=8,
        name="repo-skill",
        git_path="git://team/repo-skill",
    )
    factory = _Factory(service)
    delivery = _delivery(pool, _MissingLayoutRepository())

    result = await delivery.deliver(plan=_plan(asset), service_factory=factory)

    assert result.status is RuntimeProjectionStatus.CONVERGED
    assert [name for name, _ in pool.calls] == ["apply", "publish", "verify"]
    assert factory.calls == []


@pytest.mark.asyncio
async def test_missing_logical_item_cannot_report_converged() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime()

    async def incomplete(**kwargs):
        pool.calls.append(("apply", kwargs))
        return MappingApplyResult(status=MappingProjectionStatus.CONVERGED)

    pool.apply_mappings = incomplete
    asset = RegisteredSkillAsset(
        skill_id=8,
        name="repo-skill",
        git_path="git://team/repo-skill",
    )
    delivery = _delivery(pool, _MissingLayoutRepository())

    result = await delivery.deliver(
        plan=_plan(asset), service_factory=_Factory(service)
    )

    assert result.status is RuntimeProjectionStatus.DEGRADED
    assert [issue.code for issue in result.issues] == [
        "SKILL_MAPPING_RESULT_INVALID"
    ]


@pytest.mark.asyncio
async def test_aggregate_degraded_status_survives_empty_items() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime()

    async def aggregate_failure(**kwargs):
        pool.calls.append(("apply", kwargs))
        return MappingApplyResult(status=MappingProjectionStatus.DEGRADED)

    pool.apply_mappings = aggregate_failure
    delivery = _delivery(pool, _MissingLayoutRepository())

    result = await delivery.deliver(
        plan=_plan(),
        service_factory=_Factory(service),
    )

    assert result.status is RuntimeProjectionStatus.DEGRADED
    assert result.issues[0].code == "SKILL_MAPPING_RUNTIME_UNAVAILABLE"


@pytest.mark.asyncio
async def test_legacy_mapping_contract_unsupported_is_non_retryable() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime(fallback=True)

    async def unsupported_publish(**kwargs):
        pool.calls.append(("publish", kwargs))
        return MappingPublishResult(
            published=False,
            status=MappingProjectionStatus.DEGRADED,
            reason=MappingResultReason.ENGINE_SKILL_MAPPING_UNSUPPORTED,
            evidence={"reason": "engine_skill_mapping_unsupported"},
        )

    pool.publish_mappings = unsupported_publish
    asset = RegisteredSkillAsset(
        skill_id=8,
        name="repo-skill",
        git_path="git://team/repo-skill",
    )
    delivery = _delivery(pool, _MissingLayoutRepository())

    result = await delivery.deliver(
        plan=_plan(asset), service_factory=_Factory(service)
    )

    assert result.status is RuntimeProjectionStatus.DEGRADED
    assert result.issues[0].code == "ENGINE_SKILL_MAPPING_UNSUPPORTED"
    assert result.issues[0].retryable is False
    assert [name for name, _ in pool.calls] == ["apply", "publish"]


@pytest.mark.asyncio
async def test_legacy_verify_contract_unsupported_is_non_retryable() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime(fallback=True)

    async def unsupported_verify(**kwargs):
        pool.calls.append(("verify", kwargs))
        return MappingVerificationResult(
            valid=False,
            status=MappingProjectionStatus.DEGRADED,
            reason=MappingResultReason.ENGINE_SKILL_MAPPING_UNSUPPORTED,
        )

    pool.verify_mappings = unsupported_verify
    asset = RegisteredSkillAsset(
        skill_id=8,
        name="repo-skill",
        git_path="git://team/repo-skill",
    )
    delivery = _delivery(pool, _MissingLayoutRepository())

    result = await delivery.deliver(
        plan=_plan(asset), service_factory=_Factory(service)
    )

    assert result.status is RuntimeProjectionStatus.DEGRADED
    assert result.issues[0].code == "ENGINE_SKILL_MAPPING_UNSUPPORTED"
    assert result.issues[0].retryable is False
    assert [name for name, _ in pool.calls] == ["apply", "publish", "verify"]


@pytest.mark.asyncio
async def test_logical_issue_preserves_requested_action_and_skill_identity() -> None:
    service = _LegacyRuntimeService()
    pool = _RecordingPoolRuntime()
    asset = RegisteredSkillAsset(
        skill_id=8,
        name="runtime-name",
        git_path="git://team/package-name",
    )
    mapping = RuntimeProjectionResolver().resolve_skills((asset,)).skill_mappings[0]

    async def pending(**kwargs):
        pool.calls.append(("apply", kwargs))
        return MappingApplyResult(
            status=MappingProjectionStatus.PENDING,
            items=(
                MappingItemResult(
                    target="/diagnostic/not-the-skill-name",
                    source="/diagnostic/package-name",
                    status=MappingProjectionStatus.PENDING,
                    code="MANAGED_SOURCE_MISSING",
                    retryable=True,
                    action="APPLY",
                    mapping=mapping,
                ),
            ),
        )

    pool.apply_mappings = pending
    delivery = _delivery(pool, _MissingLayoutRepository())

    result = await delivery.deliver(
        plan=_plan(asset),
        service_factory=_Factory(service),
    )

    assert result.issues[0].resource_id == "8"
    assert result.issues[0].name == "runtime-name"
    assert result.issues[0].requested_action == "APPLY"
