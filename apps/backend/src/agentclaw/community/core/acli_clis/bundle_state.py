"""Market membership and publish metadata for the managed CLI runtime."""

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.acli_clis.bundle_commands import BUNDLE_ROOT
from agentclaw.community.core.mcp.services.cli_defaults import (
    cli_set_scope,
    default_cli_items,
)
from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.cli_bundle import (
    CliBundleRepositoryProtocol,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()

MARKET_CLI_ROOT = BUNDLE_ROOT
MARKET_CLI_RELEASE_ENV = "AGENTCLAW_MARKET_CLI_RELEASE"
MARKET_CLI_PLATFORM = "linux-amd64-arca-openclaw"


def supports_market_bundle(bot: Mapping[str, Any]) -> bool:
    return bot.get("active_engine") == "openclaw"


def frozen_market_codes(metadata: Mapping[str, Any]) -> list[str]:
    codes = metadata.get("frozen_cli_codes")
    return (
        sorted(set(codes))
        if isinstance(codes, list) and all(isinstance(code, str) for code in codes)
        else []
    )


def bundle_matches(metadata: Mapping[str, Any]) -> bool:
    return bool(
        metadata.get("bundle_sha256")
        and metadata.get("oss_key")
        and sorted(metadata.get("bundle_cli_codes") or [])
        == frozen_market_codes(metadata)
    )


def bundle_metadata(record: CliBundleRecord) -> dict[str, Any]:
    return {
        "bundle_sha256": record.bundle_sha256,
        "oss_key": record.oss_key,
        "compression": record.compression,
        "size_bytes": record.size_bytes,
        "bundle_cli_codes": list(record.cli_codes),
        "bundled_from_stage": record.stage,
        "bundled_at": (record.bundled_at or datetime.now(timezone.utc)).isoformat(),
    }


class CliBundleState:
    def __init__(
        self,
        capabilities: CapabilityDesiredStateRepositoryProtocol,
        repository: CliBundleRepositoryProtocol,
    ) -> None:
        self._capabilities = capabilities
        self._repository = repository

    def desired(self, bot: Mapping[str, Any]) -> list[str]:
        scope = cli_set_scope(bot)
        installed = self._capabilities.list_installed_clis(
            bot_id=scope.bot_id,
            owner_id=scope.owner_id,
        )
        if not installed:
            return []
        defaults = installed & default_cli_items(bot).keys()
        if defaults:
            installed -= defaults - self._capabilities.excluded_default_cli_codes(
                scope=scope
            )
        return sorted(installed)

    def draft_bundle(self, bot_pk: int) -> CliBundleRecord | None:
        try:
            return self._repository.get(
                get_current_avernet_tenant(),
                get_current_env(),
                bot_pk,
                PublishStage.DRAFT,
                MARKET_CLI_PLATFORM,
            )
        except Exception as error:
            logger.warning(
                "cli_draft_bundle_read_failed bot_pk=%s error_type=%s",
                bot_pk,
                type(error).__name__,
            )
            return None

    def freeze(self, bot: Mapping[str, Any]) -> dict[str, Any]:
        if not supports_market_bundle(bot):
            return {}
        codes = self.desired(bot)
        if not codes:
            return {"frozen_cli_codes": []}
        record = self.draft_bundle(int(bot["id"]))
        return {
            "schema_version": 1,
            "platform_key": MARKET_CLI_PLATFORM,
            "frozen_cli_codes": codes,
            **(
                bundle_metadata(record)
                if record
                else {
                    "bundle_sha256": None,
                    "oss_key": None,
                    "bundle_cli_codes": [],
                }
            ),
        }
