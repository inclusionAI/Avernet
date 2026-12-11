"""TeamClaw BCN references, separate from mutable BCN administration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id


def bcn_bot_reference(bot: Mapping[str, Any]) -> str:
    """Resolve the established TeamClaw composite identity from a Bot row.

    This is the TeamClaw registration/addressing contract, not a conversion of
    arbitrary Providers' references into BCN UUIDs. Existing qualified external
    IDs are handled by their consumers without reinterpretation.
    """
    if (
        bot.get("bot_type") not in {"personal", "service"}
        or bot["bot_id"] == "default"
        or bot.get("bot_type") == "personal" and not bot.get("entity_id")
    ):
        owner_id = bot.get("owner_id")
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("Bot owner_id is required for legacy BCN addressing")
        return f"{bot['bot_id']}:{owner_id}"
    if bot.get("bot_type") == "personal":
        return f"{bot['bot_id']}:{stable_resource_owner_id(bot)}"
    # Personal-to-service conversion preserves its original switched binding.
    ext = bot.get("ext")
    existing = ext.get("bcn_provider_bot_ref") if isinstance(ext, Mapping) else None
    if existing is not None:
        prefix = f"{bot['bot_id']}:"
        if (
            not isinstance(existing, str)
            or not existing.startswith(prefix)
            or not existing[len(prefix):].strip()
        ):
            raise ValueError("Invalid stored BCN provider reference")
        return existing
    return f"{bot['bot_id']}:{stable_resource_owner_id(bot)}"


def provider_address_kwargs(bot: Mapping[str, Any]) -> dict[str, str]:
    """Supply stable personal/service references; preserve default/desktop signatures."""
    if bot.get("bot_type") not in {"personal", "service"} or bot["bot_id"] == "default":
        return {}
    # Incomplete historical personal rows remain operable under their legacy
    # address; handoff admission separately requires a nonempty entity.
    if bot.get("bot_type") == "personal" and not bot.get("entity_id"):
        return {}
    return {"provider_bot_ref": bcn_bot_reference(bot)}
