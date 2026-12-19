"""Scope of the shared collaboration added to personal cloud Bots.

Coding and desktop Bots keep their existing engine/session-owned workflows.
Service Bots are handled by their existing callers, independently of this scope.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentclaw.community.core.spaces.models import SpaceType
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.spaces.errors import SpaceNotFoundError
from agentclaw.community.core.workspace.runtime_identity import engine_form_of, normalize_runtime_engine


def is_personal_cloud_collaboration_candidate(bot: Mapping[str, Any]) -> bool:
    """Exclude coding engines (including legacy spellings) and desktop assets."""
    engine = normalize_runtime_engine(bot.get("active_engine"))
    return (
        bot.get("bot_type") in (None, "", "personal")
        and engine.replace("_", "") not in {"aicoding", "applicationcoding", "claudecode"}
        and engine_form_of(bot.get("template_config"), bot.get("ext")) != "aicoding"
        and (bot.get("template_type") or "").strip().lower() not in {
            "personalcoding", "applicationcoding", "generalcc"
        }
    )


def is_team_personal_collaboration(
    bot: Mapping[str, Any], space_access: SpaceAccessServiceProtocol
) -> bool:
    """Require a real Team Space; malformed/missing references grant nothing."""
    if not is_personal_cloud_collaboration_candidate(bot):
        return False
    reference = bot.get("space_id")
    if reference in (None, "") or str(reference).startswith("personal:"):
        return False
    try:
        space = space_access.require_space_reference(space_ref=str(reference))
    except (SpaceNotFoundError, ValueError):
        return False
    return space.space_type is SpaceType.TEAM
