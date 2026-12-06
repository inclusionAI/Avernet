"""Effective CLI membership in a Bot's control-plane desired state."""

from collections.abc import Mapping
from typing import Any

from agentclaw.community.core.mcp.services.cli_defaults import (
    ACLI_ENGINES,
    cli_set_scope,
    default_cli_items,
)
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)


class BotCliCollector:
    """Resolve desired CLI codes from installations and applicable defaults."""

    def __init__(self, repository: CapabilityDesiredStateRepositoryProtocol) -> None:
        self._repository = repository

    def collect_bot_active_clis(
        self, bot: Mapping[str, Any], *, publish_id: str | None = None,
    ) -> set[str]:
        """Collect effective draft CLI codes; publish_id is reserved for Phase 2."""
        if bot.get("active_engine") not in ACLI_ENGINES:
            return set()
        scope = cli_set_scope(bot)
        installed = self._repository.list_installed_clis(
            bot_id=scope.bot_id, owner_id=scope.owner_id,
        )
        defaults = default_cli_items(bot)
        if not defaults:
            return installed
        excluded = self._repository.excluded_default_cli_codes(scope=scope)
        return installed | (defaults.keys() - excluded)
