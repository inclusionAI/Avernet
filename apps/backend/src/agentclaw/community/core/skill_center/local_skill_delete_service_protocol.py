"""Service API for public Bot-owned Local Skill deletion."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


from agentclaw.community.core.ports.skill_package_upload_port import LocalSkillDeletionBatch


@runtime_checkable
class LocalSkillDeleteServiceProtocol(Protocol):
    """Delete one inactive Bot-owned Local Skill by deployment-wide ID."""

    async def delete_local_skills_batch(
        self, *, bot_id: str, owner_id: str, user_id: str, skill_ids: frozenset[int],
    ) -> LocalSkillDeletionBatch: ...

    async def delete_local_skill(
        self, *, skill_id: str, owner_id: str, user_id: str
    ) -> None: ...
