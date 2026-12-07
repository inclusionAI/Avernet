"""Effective CLI membership in a Bot's control-plane desired state."""

from collections.abc import Callable, Mapping
from typing import Any

from agentclaw.community.core.acli_clis.bundle_state import frozen_market_codes
from agentclaw.community.core.mcp.services.cli_defaults import (
    ACLI_ENGINES,
    cli_set_scope,
    default_cli_items,
)
from agentclaw.community.core.repository.protocols.capability_desired_state import (
    CapabilityDesiredStateRepositoryProtocol,
)

from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.utils.env_utils import get_current_env


class BotCliCollector:
    """Resolve desired CLI codes from installations and applicable defaults."""

    def __init__(
        self, repository: CapabilityDesiredStateRepositoryProtocol,
        publishes: Callable[[], BotPublishRepositoryProtocol] | None = None,
    ) -> None:
        self._repository = repository
        self._publishes = publishes

    def collect_bot_active_clis(
        self, bot: Mapping[str, Any], *, publish_id: int | str | None = None,
    ) -> set[str]:
        """Merge applicable Default CLI codes with the requested runtime market set."""
        if bot.get("active_engine") not in ACLI_ENGINES:
            return set()
        scope = cli_set_scope(bot)
        if publish_id is None:
            installed = self._repository.list_installed_clis(
                bot_id=scope.bot_id, owner_id=scope.owner_id,
            )
        else:
            if self._publishes is None:
                raise ValueError("publish repository is required to collect frozen CLIs")
            record = self._publishes().get_by_id(int(publish_id))
            if record is None or record.source_bot_pk != int(bot["id"]) or record.env != get_current_env():
                raise ValueError("CLI release does not belong to this Bot")
            installed = set(frozen_market_codes((record.ext or {}).get("managed_cli") or {}))
        defaults = default_cli_items(bot)
        if not defaults:
            return installed
        excluded = self._repository.excluded_default_cli_codes(scope=scope)
        return installed | (defaults.keys() - excluded)
