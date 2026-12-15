"""Core contract for reading a Bot's active capability state."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.repository.capability_desired_state_types import InstallationFlushPlan
    # Deferred: skills_pool consumers import this contract while their own
    # package __init__ is still executing, so a module-level import of
    # skills_pool.models here would close an import cycle.
    from agentclaw.community.core.skills_pool.models import RegisteredSkillAsset


@dataclass(frozen=True)
class BotCapabilitySnapshot:
    """One reader-backed projection input, never cached across mutations.

    This groups reads, not a database isolation guarantee. Normal projections
    synchronize first; read_effective_mcp_inputs deliberately skips that step
    and augments MCP codes with unmaterialized Default associations. Engine
    policy defaults remain the effective-MCP collector's concern.
    """

    bot_id: str
    owner_id: str  # Immutable Bot entity locator; retained legacy field name.
    skills: tuple[RegisteredSkillAsset, ...]
    installed_mcp_server_codes: frozenset[str]


@runtime_checkable
class BotCapabilityStateReaderProtocol(Protocol):
    """The one read model for a Bot's active capabilities.

    Installation is the active-identity source of truth.  The configured
    migration mode materializes either full legacy SkillSet state or only the
    applicable Default+exclusion state before effective reads.  The reader
    never triggers a runtime projection. The explicit MCP input read skips
    installation synchronization and includes unmaterialized Default MCPs.
    """

    def member_skill_ids(self, *, bot: Mapping[str, Any]) -> frozenset[int]:
        """Read which Skills the Bot's Sets bring to it, without a flush.

        The listing filter needs this half of the flush plan: a bridged
        Skill belongs on the page even though only a Set ties it to the Bot.
        """
        ...

    def initialize_installations(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
    ) -> None:
        """Initialize a newly persisted Bot's Installation rows without Runtime I/O."""
        ...

    def synchronize_installations(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
    ) -> InstallationFlushPlan:
        """Materialize the configured reader scope before an effective read."""
        ...

    def active_skill_assets(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
    ) -> tuple[RegisteredSkillAsset, ...]:
        """Flush, then return Runtime-ready assets with exact Center Versions."""
        ...

    def local_skill_assets(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
    ) -> tuple[RegisteredSkillAsset, ...]:
        """Return every Bot-owned Local asset, including inactive rows."""
        ...

    def active_capabilities(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
        synchronize: bool = True,
    ) -> BotCapabilitySnapshot:
        """Read exact Skills and installed MCP codes, synchronizing by default.

        Consume only within the current projection; after a write or retry,
        obtain a new snapshot. This does not include engine Policy MCPs.
        Callers holding the Bot write lock must synchronize before taking it.
        """
        ...

    def read_effective_mcp_inputs(
        self, *, bot_id: str, owner_id: str, bot: Mapping[str, Any] | None = None,
    ) -> BotCapabilitySnapshot:
        """Read installed assets plus applicable Default MCP members without flush.

        Default Set precedence and per-Bot exclusions apply. Unmaterialized
        Default Skills and their MCP dependencies are deliberately not inferred.
        Engine/template policy MCPs remain the effective collector's concern.
        """
        ...

    def active_mcp_server_codes(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
    ) -> frozenset[str]:
        """Flush, then read ``ac_bot_mcp_installation``."""
        ...


__all__ = ["BotCapabilitySnapshot", "BotCapabilityStateReaderProtocol"]
