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
    """Resolve callable CLI supply from managed intent and applicable defaults."""

    def __init__(
        self, repository: CapabilityDesiredStateRepositoryProtocol,
    ) -> None:
        self._repository = repository

    def collect_bot_active_clis(
        self, bot: Mapping[str, Any],
    ) -> set[str]:
        """Merge applicable Default CLI codes with the managed market supply."""
        if bot.get("active_engine") not in ACLI_ENGINES:
            return set()
        scope = cli_set_scope(bot)
        managed = self._repository.list_managed_cli_codes(scope=scope, bot_pk=int(bot["id"]))
        defaults = default_cli_items(bot)
        if not defaults:
            return managed
        excluded = self._repository.excluded_default_cli_codes(scope=scope)
        return managed | (defaults.keys() - excluded)
