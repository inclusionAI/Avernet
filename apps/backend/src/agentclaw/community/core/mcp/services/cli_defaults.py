"""Resolve the two sources of CLI supply provided by the Default SkillSet."""

from collections.abc import Mapping
from typing import Any

from agentclaw.community.core.mcp.services._defaults import get_default_cli_items
from agentclaw.community.core.mcp.services.cli_capabilities import CliCapabilityManifestResolver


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
