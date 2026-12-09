"""Runtime-configurable Installation Reader migration gate."""

from __future__ import annotations

import json
from typing import Any

from agentclaw.community.core.repository.protocols.config import CommonConfigRepositoryProtocol
from agentclaw.community.core.skill_center.default_skill_allowlist import (
    DefaultSkillAllowlistConfig,
    DefaultSkillAllowlistConfigError,
    DefaultSkillAllowlistSnapshot,
    PARAM_CODE as ALLOWLIST_PARAM_CODE,
)

from agentclaw.community.core.common_config.common_config_service_protocol import (
    CommonConfigServiceProtocol,
)
from agentclaw.community.log import get_logger


logger = get_logger()

INSTALLATION_READ_BUSINESS_CODE = "skill_installation"
INSTALLATION_READ_PARAM_CODE = "default_sync_only"


class InstallationReadConfig:
    """Resolve the migration mode from ``ac_common_config`` for one environment.

    A missing, disabled, unreadable, or malformed record deliberately keeps the
    complete repair path enabled. The value is read on each effective-capability
    access so an operator can roll an accepted environment back through DB
    configuration without waiting for a process restart or release.

    ``default_sync_only`` constructor argument exists only for direct unit-test wiring. The
    production DI binding always supplies ``common_config_service`` and ``env``.
    """

    def __init__(
        self,
        default_sync_only: bool = False,
        *,
        common_config_service: CommonConfigServiceProtocol | None = None,
        env: str | None = None,
        repository: CommonConfigRepositoryProtocol | None = None,
    ) -> None:
        self._static_default_sync_only = default_sync_only
        self._common_config_service = common_config_service
        self._env = env
        self._repository = repository

    def resolve(self) -> tuple[bool, DefaultSkillAllowlistSnapshot | None]:
        """Read the mode selector and allowlist together for one reader operation."""
        if self._repository is None or self._env is None:
            return self.default_sync_only, None
        try:
            rows = self._repository.get_by_biz_params(
                business_code=INSTALLATION_READ_BUSINESS_CODE,
                param_codes=(INSTALLATION_READ_PARAM_CODE, ALLOWLIST_PARAM_CODE),
                env=self._env,
            )
        except Exception as exc:
            raise DefaultSkillAllowlistConfigError("Cannot read Default Skill allowlist configuration") from exc
        allowlist = DefaultSkillAllowlistConfig.snapshot_from_record(rows.get(ALLOWLIST_PARAM_CODE))
        mode = rows.get(INSTALLATION_READ_PARAM_CODE)
        if mode is None or mode.enable != "1":
            return False, allowlist
        try:
            value = json.loads(mode.param_value) if mode.param_value is not None else None
        except (ValueError, RecursionError):
            value = mode.param_value
        return self._is_default_only(value), allowlist

    @property
    def default_sync_only(self) -> bool:
        """Return the current environment's DB-owned migration switch."""
        if self._common_config_service is None or self._env is None:
            return self._static_default_sync_only
        try:
            value: Any = self._common_config_service.get_value(
                business_code=INSTALLATION_READ_BUSINESS_CODE,
                param_code=INSTALLATION_READ_PARAM_CODE,
                env=self._env,
                default=False,
                only_enabled=True,
            )
        except Exception:
            logger.exception(
                "[installation_read_config] common config read failed env=%s; "
                "retaining complete installation repair",
                self._env,
            )
            return False
        return self._is_default_only(value)

    def _is_default_only(self, value: Any) -> bool:
        if type(value) is bool:
            return value
        if value is not False:
            logger.warning(
                "[installation_read_config] invalid common config value env=%s "
                "business_code=%s param_code=%s value=%r; retaining complete repair",
                self._env,
                INSTALLATION_READ_BUSINESS_CODE,
                INSTALLATION_READ_PARAM_CODE,
                value,
            )
        return False
