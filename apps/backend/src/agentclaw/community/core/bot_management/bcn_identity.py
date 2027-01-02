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


def bcn_channel_binding_targets(
    bot: Mapping[str, Any],
    owner_id: str,
    primary_ref: str,
) -> list[str]:
    """Return additional composite ``{bot_id}:{identity}`` targets beyond ``primary_ref``.

    The BCN channel management UI binds channels to ``{bot_id}:{entity_id or owner_id}``,
    which can differ from the Provider Bot registration reference (for example, desktop
    bots registered under ``{bot_id}:{owner_id}`` while channel bindings use
    ``{bot_id}:{entity_id}``, or personal-to-service bots retaining a stored
    ``bcn_provider_bot_ref``). The shared ``default`` bot is excluded.
    """
    bot_id = str(bot.get("bot_id") or "").strip()
    if not bot_id or bot_id == "default":
        return []
    candidates: list[str] = []
    for raw_identity in (bot.get("entity_id"), bot.get("owner_id"), owner_id):
        if not isinstance(raw_identity, str):
            continue
        identity = raw_identity.strip()
        if not identity:
            continue
        target = f"{bot_id}:{identity}"
        if target != primary_ref and target not in candidates:
            candidates.append(target)
    return candidates


def channel_cleanup_identity_ids(
    bot: Mapping[str, Any],
    owner_id: str,
    extra_identity_ids: tuple[str, ...] = (),
) -> list[str]:
    """Return deduplicated ``ac_channel_config.identity_id`` values scoped to this Bot.

    Includes any valid original-owner suffix preserved in
    ``ext["bcn_provider_bot_ref"]`` (for personal-to-service bots handed off to
    a new owner) and excludes the shared default template identity
    ``aideskdingding``.
    """
    bot_id = str(bot.get("bot_id") or "").strip()
    ext = bot.get("ext")
    stored_ref = ext.get("bcn_provider_bot_ref") if isinstance(ext, Mapping) else None
    stored_identity: str | None = None
    if (
        bot_id
        and isinstance(stored_ref, str)
        and stored_ref.startswith(f"{bot_id}:")
    ):
        suffix = stored_ref[len(bot_id) + 1 :]
        if suffix.strip() and suffix == suffix.strip():
            stored_identity = suffix

    identities: list[str] = []
    for raw in (
        bot.get("entity_id"),
        bot.get("owner_id"),
        owner_id,
        stored_identity,
        *extra_identity_ids,
    ):
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value or value == "aideskdingding":
            continue
        if value not in identities:
            identities.append(value)
    return identities
