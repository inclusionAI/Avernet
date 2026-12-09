"""Scoped membership queries shared by single-Set and batched readers."""

from collections.abc import Sequence
from itertools import batched

from sqlalchemy import and_, func, or_

from agentclaw.community.core.models.mcp import SkillSetMCPServer
from agentclaw.community.core.models.skill import Skill, SkillSetSkill
from agentclaw.community.utils.env_utils import get_current_env


_SET_BATCH_SIZE = 500


def ordinary_skill_members_by_set(
    scope, session, *, skill_set_ids: Sequence[int],
    excluded_raw_ids: frozenset[int] = frozenset(),
) -> tuple[dict[int, set[int]], set[int]]:
    """Return resolved ordinary members and Set IDs with missing Center identity."""
    members: dict[int, set[int]] = {set_id: set() for set_id in skill_set_ids}
    missing_identity: set[int] = set()
    env = get_current_env()
    for batch in batched(skill_set_ids, _SET_BATCH_SIZE):
        membership_filters = (
            SkillSetSkill.skill_set_id.in_(batch),
            SkillSetSkill.skill_id.notin_(excluded_raw_ids),
            SkillSetSkill.env == env,
        )
        malformed = (
            scope(session.query(SkillSetSkill.skill_set_id), SkillSetSkill)
            .join(Skill, SkillSetSkill.skill_id == Skill.id)
            .filter(
                *membership_filters,
                Skill.git_path.like("center://%"),
                or_(
                    SkillSetSkill.skill_uuid.is_(None),
                    func.trim(SkillSetSkill.skill_uuid) == "",
                ),
            )
            .distinct()
            .all()
        )
        missing_identity.update(int(set_id) for (set_id,) in malformed)
        if len(malformed) == len(batch):
            continue

        member_query = scope(session.query(SkillSetSkill.skill_set_id, Skill.id), Skill)
        non_center = member_query.join(SkillSetSkill, SkillSetSkill.skill_id == Skill.id).filter(
            *membership_filters, ~Skill.git_path.like("center://%"),
        )
        latest = (
            scope(session.query(Skill.skill_uuid, func.max(Skill.version).label("mv")), Skill)
            .filter(Skill.skill_uuid.isnot(None), Skill.status == "PUBLISHED")
            .group_by(Skill.skill_uuid)
            .subquery()
        )
        center = (
            member_query.join(SkillSetSkill, SkillSetSkill.skill_uuid == Skill.skill_uuid)
            .join(latest, and_(Skill.skill_uuid == latest.c.skill_uuid, Skill.version == latest.c.mv))
            .filter(
                *membership_filters,
                Skill.git_path.like("center://%"),
                Skill.status == "PUBLISHED",
            )
        )
        for query in (non_center, center):
            for set_id, skill_id in query.all():
                members[int(set_id)].add(int(skill_id))
    return members, missing_identity


def mcp_members_by_set(scope, session, *, skill_set_ids: Sequence[int]) -> dict[int, set[str]]:
    """Group scoped MCP membership codes by Set ID."""
    members: dict[int, set[str]] = {set_id: set() for set_id in skill_set_ids}
    for batch in batched(skill_set_ids, _SET_BATCH_SIZE):
        query = scope(
            session.query(SkillSetMCPServer.skill_set_id, SkillSetMCPServer.server_code),
            SkillSetMCPServer,
        ).filter(SkillSetMCPServer.skill_set_id.in_(batch))
        for set_id, server_code in query.all():
            members[int(set_id)].add(str(server_code))
    return members
