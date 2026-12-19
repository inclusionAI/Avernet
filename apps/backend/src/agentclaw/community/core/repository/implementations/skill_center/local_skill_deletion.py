"""Read and recheck hard-delete blockers for exact Skill assets."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, func

from agentclaw.community.core.models import (
    BotSkillInstallation,
    SkillDraftEditLease,
    SkillGrant,
    SkillPublicationAttempt,
    SkillSetSkill,
    SkillSpaceBinding,
    SkillVersion,
)
from agentclaw.community.core.models.skill import AcSkillMember
from agentclaw.community.core.models.space_skill import SkillDraftUpgradeRequest
from agentclaw.community.core.repository.protocols.skill_center_types import LocalSkillDeletionCandidate
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.core.skill_center.errors import SkillAssetInUseError
from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion
from agentclaw.community.utils.env_utils import get_current_env
from .bot_mutation_fence import require_locked_capability_bot, verify_runtime_binding_for_write


def deletion_blockers(db, skills, *, env: str) -> dict[int, dict[str, int]]:
    """Keep the same blocker counts for a single asset or a whole batch."""
    blockers = {
        int(skill.id): dict(
            installation=0, membership=0, grant=0, space_binding=0,
            draft=int(skill.draft_status is not None), publication=0, version=0,
        )
        for skill in skills
    }
    if not blockers:
        return {}
    for model, kind in (
        (BotSkillInstallation, "installation"),
        (SkillGrant, "grant"),
        (SkillSpaceBinding, "space_binding"),
        (SkillVersion, "version"),
        (SkillPublicationAttempt, "publication"),
        (SkillDraftEditLease, "draft"),
        (SkillDraftUpgradeRequest, "draft"),
    ):
        for skill_id, count in db.query(model.skill_id, func.count()).filter(
            model.env == env, model.skill_id.in_(blockers),
        ).group_by(model.skill_id):
            blockers[skill_id][kind] += count

    # Count raw and historical UUID references independently, excluding the
    # rows counted by raw ID from the UUID count for that same asset.
    asset = type(skills[0])
    for skill_id, count in db.query(SkillSetSkill.skill_id, func.count()).filter(
        SkillSetSkill.skill_id.in_(blockers), SkillSetSkill.env == env,
    ).group_by(SkillSetSkill.skill_id):
        blockers[skill_id]["membership"] += count
    uuids = {skill.skill_uuid for skill in skills if skill.skill_uuid}
    if uuids:
        for skill_id, count in db.query(asset.id, func.count()).join(
            SkillSetSkill,
            and_(SkillSetSkill.skill_uuid == asset.skill_uuid, SkillSetSkill.skill_id != asset.id),
        ).filter(
            asset.id.in_(blockers), SkillSetSkill.skill_uuid.in_(uuids), SkillSetSkill.env == env,
        ).group_by(asset.id):
            blockers[skill_id]["membership"] += count
        # Legacy member grants are global because they have no tenant or env.
        for skill_id, count in db.query(asset.id, func.count()).join(
            AcSkillMember, AcSkillMember.skill_uuid == asset.skill_uuid,
        ).filter(
            asset.id.in_(blockers), AcSkillMember.skill_uuid.in_(uuids),
        ).group_by(asset.id):
            blockers[skill_id]["grant"] += count
    return blockers


class LocalSkillDeletionCommands:
    @staticmethod
    def _require_unreferenced_for_delete(db, skill, *, env: str | None = None) -> None:
        blockers = deletion_blockers(db, [skill], env=env or get_current_env())[int(skill.id)]
        if any(blockers.values()):
            raise SkillAssetInUseError(blockers)

    def _local_skill_rows(self, db, *, bot_id: str, owner_id: str, skill_ids: frozenset[int]):
        return db.query(self.Skill).filter(
            self.Skill.id.in_(skill_ids),
            self.Skill.env == get_current_env(),
            self.Skill.user_id == owner_id,
            self.Skill.bolt_id == bot_id,
            self.Skill.git_path.like("local://%"),
        ).order_by(self.Skill.id)

    def preflight_local_skill_deletion(
        self, *, bot_id: str, owner_id: str, skill_ids: frozenset[int],
    ) -> dict[int, LocalSkillDeletionCandidate]:
        with self._db.orm_session() as db:
            rows = self._local_skill_rows(
                db, bot_id=bot_id, owner_id=owner_id, skill_ids=skill_ids,
            ).all()
            env = get_current_env()
            blockers = deletion_blockers(db, rows, env=env)
            installed_candidates = {
                skill_id for skill_id, counts in blockers.items() if counts["installation"]
            }
            installed_here = set()
            if installed_candidates:
                installed_here = {
                    skill_id for (skill_id,) in db.query(BotSkillInstallation.skill_id).filter(
                        BotSkillInstallation.env == env,
                        BotSkillInstallation.avernet_tenant == get_current_avernet_tenant(),
                        BotSkillInstallation.bot_id == bot_id,
                        BotSkillInstallation.owner_id == owner_id,
                        BotSkillInstallation.skill_id.in_(installed_candidates),
                    )
                }
            return {
                int(row.id): LocalSkillDeletionCandidate(
                    name=str(row.name),
                    git_path=str(row.git_path),
                    retained_by_apply=row.id in installed_here or bool(blockers[row.id]["membership"]),
                    blockers=blockers[row.id],
                )
                for row in rows
            }

    def delete_bot_local_skills(
        self, *, owner_id: str, bot_id: str, packages: dict[int, tuple[str, str]],
    ) -> frozenset[int]:
        """Only remove unchanged, still-unreferenced assets after file I/O."""
        if not packages:
            return frozenset()
        with self._db.transactional_orm_session() as db:
            bot = require_locked_capability_bot(db, bot_id=bot_id, entity_id=owner_id)
            verify_runtime_binding_for_write(db, bot_id=bot_id, entity_id=owner_id, locked_bot=bot)
            rows = self._local_skill_rows(
                db, bot_id=bot_id, owner_id=owner_id, skill_ids=frozenset(packages),
            ).with_for_update().all()
            blockers = deletion_blockers(db, rows, env=get_current_env())
            deleted = frozenset(
                int(row.id) for row in rows
                if packages[int(row.id)] == (row.name, row.git_path)
                and not any(blockers[int(row.id)].values())
            )
            if deleted:
                db.query(DefaultSkillsetSkillExclusion).filter(
                    DefaultSkillsetSkillExclusion.user_id == owner_id,
                    DefaultSkillsetSkillExclusion.bot_id == bot_id,
                    DefaultSkillsetSkillExclusion.skill_id.in_(deleted),
                ).delete(synchronize_session=False)
                self._local_skill_rows(
                    db, bot_id=bot_id, owner_id=owner_id, skill_ids=deleted,
                ).order_by(None).delete(synchronize_session=False)
            return deleted
