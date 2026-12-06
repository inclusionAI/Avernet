"""Resolve the two sources of CLI supply provided by the Default SkillSet."""

from collections.abc import Mapping
from typing import Any

from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.mcp.services._defaults import get_default_cli_items
from agentclaw.community.core.mcp.services.cli_capabilities import CliCapabilityManifestResolver

from agentclaw.community.core.repository.capability_desired_state_types import CliSetScope
from agentclaw.community.core.workspace.skill_layout import runtime_layout_engine_for_bot


# Engines whose containers expose the market ACLI endpoints.
ACLI_ENGINES = frozenset({"openclaw", "claude_code", "teclaw"})


def cli_set_scope(bot: Mapping[str, Any]) -> CliSetScope:
    engine = str(bot.get("active_engine") or "")
    candidates = tuple(dict.fromkeys((runtime_layout_engine_for_bot(bot), engine)))
    return CliSetScope(str(bot["bot_id"]), stable_resource_owner_id(bot), engine, candidates)


def default_cli_items(
    bot: Mapping[str, Any], manifest: CliCapabilityManifestResolver | None = None,
) -> dict[str, dict]:
    engine = str(bot.get("active_engine") or "")
    template = bot.get("template_type")
    ext_info = bot.get("ext_info") or bot.get("ext")
    if not isinstance(ext_info, Mapping) and isinstance(bot.get("template_config"), Mapping):
        ext_info = {"template_config": bot["template_config"]}
    static_items = get_default_cli_items(
        engine,
        template if isinstance(template, str) else None,
        ext_info=ext_info if isinstance(ext_info, Mapping) else None,
    )
    yaml_items = (manifest or CliCapabilityManifestResolver()).required_cli_items(
        engine, template if isinstance(template, str) else None,
    )
    return {str(item["cli_code"]): item for item in (*static_items, *yaml_items)}


def excluded_default_cli_codes(identity_repository: object, bot: Mapping[str, Any]) -> set[str]:
    """Read exclusions when the deployment uses the current identity repository."""
    reader = getattr(type(identity_repository), "list_default_cli_exclusions", None)
    return reader(identity_repository, bot=bot) if reader is not None else set()
