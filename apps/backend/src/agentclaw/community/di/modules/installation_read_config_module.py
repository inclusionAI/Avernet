"""Installation Reader binding for the DB-owned completed-backfill gate."""

from __future__ import annotations

from injector import Binder, Module, provider, singleton

from agentclaw.community.api.common_config_service import CommonConfigServiceProtocol
from agentclaw.community.api.default_skill_allowlist_ops import DefaultSkillAllowlistOpsProtocol
from agentclaw.community.core.repository.implementations.skill_center.default_skill_allowlist_ops import (
    DefaultSkillAllowlistOpsRepository,
)
from agentclaw.community.core.repository.protocols.default_skill_allowlist import (
    DefaultSkillAllowlistOpsRepositoryProtocol,
)
from agentclaw.community.core.skill_center.services.default_skill_allowlist_ops_service import (
    DefaultSkillAllowlistOpsService,
)
from agentclaw.community.core.skill_center.installation_read_config import InstallationReadConfig
from agentclaw.community.utils.env_utils import get_current_env


from agentclaw.community.core.repository.protocols.config import CommonConfigRepositoryProtocol
from agentclaw.community.core.skill_center.default_skill_allowlist import DefaultSkillAllowlistConfig


class InstallationReadConfigModule(Module):
    """Bind a runtime DB-configured Installation Reader mode."""

    def configure(self, binder: Binder) -> None:
        binder.bind(DefaultSkillAllowlistOpsRepositoryProtocol, to=DefaultSkillAllowlistOpsRepository, scope=singleton)
        binder.bind(DefaultSkillAllowlistOpsProtocol, to=DefaultSkillAllowlistOpsService, scope=singleton)

    @singleton
    @provider
    def default_skill_allowlist(
        self, repository: CommonConfigRepositoryProtocol
    ) -> DefaultSkillAllowlistConfig:
        return DefaultSkillAllowlistConfig(repository)

    @singleton
    @provider
    def installation_read(
        self, common_config_service: CommonConfigServiceProtocol, repository: CommonConfigRepositoryProtocol
    ) -> InstallationReadConfig:
        """Use the normalized deployment environment's ``ac_common_config`` row."""
        return InstallationReadConfig(
            common_config_service=common_config_service,
            env=get_current_env(),
            repository=repository,
        )
