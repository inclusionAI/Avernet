"""Skills Pool 领域服务依赖的运行时与资产仓储端口。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from agentclaw.community.core.devices.services.device_context import DeviceContext
from agentclaw.community.core.skill_center.center_content_distribution import (
    CenterContentRequest,
)
from agentclaw.community.core.skill_center.services.runtime_layout_probe import (
    RuntimeLayoutProbeResult,
)
from agentclaw.community.core.skills_pool.models import (
    MappingApplyMode,
    MappingApplyResult,
    MappingPublishResult,
    MappingVerificationResult,
    PoolCutoverResult,
    PoolSkillMapping,
    SkillMappingSourceLayout,
)
from agentclaw.community.core.skills_pool.quarantine import RuntimeQuarantineCleanupResult
from agentclaw.community.core.repository.protocols.skills_pool import SkillsPoolSkillRepositoryProtocol


class LegacyMappingApplyRequired(RuntimeError):
    """The verified target is an older Engine without the daily apply route."""

    def __init__(self, *, route_missing: bool = False) -> None:
        super().__init__()
        self.route_missing = route_missing


class CenterContentContractUnsupported(RuntimeError):
    """The target explicitly rejected the additive Center content contract."""


@runtime_checkable
class SkillsPoolRuntimeProtocol(Protocol):
    """当前运行环境上的探测、切换和 mapping 边界。"""

    async def probe(
        self,
        *,
        bot_id: str,
        user_id: str,
        engine: str,
        context: DeviceContext | None = None,
    ) -> RuntimeLayoutProbeResult: ...

    async def apply_mappings(
        self,
        *,
        context: DeviceContext,
        engine: str,
        mappings: list[PoolSkillMapping],
        retired_mappings: Sequence[PoolSkillMapping] = (),
        source_layout: SkillMappingSourceLayout = SkillMappingSourceLayout.POOL,
        center_content: CenterContentRequest | None = None,
    ) -> MappingApplyResult: ...

    async def cutover(
        self,
        *,
        bot_id: str,
        user_id: str,
        migration_generation: str,
        preparation_id: str,
        registered_local_names: list[str],
        mappings: list[PoolSkillMapping],
        mapping_contract_version: str = "skills-pool-mapping-v2",
    ) -> PoolCutoverResult: ...

    async def rollback_to_legacy(
        self,
        *,
        bot_id: str,
        user_id: str,
        rollback_generation: str,
        registered_local_names: list[str],
    ) -> PoolCutoverResult: ...

    async def cleanup_quarantine(
        self,
        *,
        bot_id: str,
        user_id: str,
        engine: str,
        migration_generation: str,
    ) -> RuntimeQuarantineCleanupResult: ...

    async def publish_mappings(
        self,
        *,
        bot_id: str,
        user_id: str,
        mappings: list[PoolSkillMapping],
        retired_mappings: Sequence[PoolSkillMapping] = (),
        source_layout: SkillMappingSourceLayout = SkillMappingSourceLayout.POOL,
        mapping_contract_version: str = "skills-pool-mapping-v2",
        apply_mode: MappingApplyMode = MappingApplyMode.STRICT,
    ) -> MappingPublishResult: ...

    async def verify_mappings(
        self,
        *,
        bot_id: str,
        user_id: str,
        mappings: list[PoolSkillMapping],
        retired_mappings: Sequence[PoolSkillMapping] = (),
        source_layout: SkillMappingSourceLayout = SkillMappingSourceLayout.POOL,
        mapping_contract_version: str = "skills-pool-mapping-v2",
        apply_mode: MappingApplyMode = MappingApplyMode.STRICT,
    ) -> MappingVerificationResult: ...


__all__ = [
    "LegacyMappingApplyRequired",
    "CenterContentContractUnsupported",
    "SkillsPoolRuntimeProtocol",
    "SkillsPoolSkillRepositoryProtocol",
]
