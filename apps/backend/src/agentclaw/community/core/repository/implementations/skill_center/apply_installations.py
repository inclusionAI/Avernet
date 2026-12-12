"""Persist the Skill and MCP installations for a Skill Set Apply."""

from collections.abc import Collection, Mapping

from sqlalchemy.orm import Session

from agentclaw.community.core.models.skill_installation_source import SkillInstallationSourceKind
from agentclaw.community.core.skill_center.skill_set_apply import BotCapabilityScope

from .tables import mcp_installations, skill_installations


def apply_installations(
    session: Session,
    scope: BotCapabilityScope,
    before_skills: Collection[int],
    before_mcps: Collection[str],
    active_skills: Mapping[int, tuple[SkillInstallationSourceKind, int]],
    active_mcps: Collection[str],
    default_skill_ids: Collection[int],
    default_mcp_codes: Collection[str],
) -> tuple[bool, bool]:
    changed, default_changed = False, False
    for skill_id, (kind, set_id) in active_skills.items():
        wrote = skill_installations.install(
            session,
            bot_id=scope.bot_id,
            owner_id=scope.owner_id,
            env=scope.env,
            skill_id=skill_id,
            source_kind=kind,
            source_set_id=set_id,
        )
        changed = changed or wrote
        default_changed = default_changed or (
            wrote and skill_id in default_skill_ids
        )
    changed = (
        bool(
            skill_installations.uninstall(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                env=scope.env,
                skill_ids=set(before_skills) - set(active_skills),
            )
        )
        or changed
    )
    for code in active_mcps:
        wrote = mcp_installations.install(
            session,
            bot_id=scope.bot_id,
            owner_id=scope.owner_id,
            env=scope.env,
            server_code=code,
        )
        changed = changed or wrote
        default_changed = default_changed or (wrote and code in default_mcp_codes)
    changed = (
        bool(
            mcp_installations.uninstall(
                session,
                bot_id=scope.bot_id,
                owner_id=scope.owner_id,
                env=scope.env,
                server_codes=set(before_mcps) - set(active_mcps),
            )
        )
        or changed
    )
    return changed, default_changed
