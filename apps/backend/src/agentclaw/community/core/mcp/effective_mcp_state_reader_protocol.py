"""Core port for reading the MCPs effectively consumed by one Bot."""

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class EffectiveMCPStateReaderProtocol(Protocol):
    """Read MCP consumer supply without reconciling Installation.

    Includes installed MCPs, unexcluded applicable Default MCP association
    members, engine/template policy and installed Skill dependencies. Does not
    infer unmaterialized Default Skills or their MCP dependencies.
    """

    def effective_mcp_server_codes(
        self,
        *,
        bot_id: str,
        owner_id: str,
        bot: Mapping[str, Any] | None = None,
    ) -> frozenset[str]: ...


__all__ = ["EffectiveMCPStateReaderProtocol"]
