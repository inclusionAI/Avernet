"""ORM-backed Skill repository and compatibility exports."""

from __future__ import annotations

import json
from typing import Optional

from injector import inject
from sqlalchemy import func

from agentclaw.community.log import get_logger
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import (
    verify_runtime_binding_for_write,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.repository.protocols.skill_center import (
    SkillRepository as SkillRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.skills_pool import SkillsPoolSkillRepositoryProtocol

logger = get_logger()


from .skill_row_format import (
    _format_user_id, _normalize_user_id, _skill_to_dict,
)


from .skill_catalog_queries import SkillCatalogQueries
from .local_skill_deletion import LocalSkillDeletionCommands
from .skill_set import SkillSetRepository as SkillSetRepository

class SkillRepository(
    SkillCatalogQueries,
    LocalSkillDeletionCommands,
    SkillRepositoryProtocol,
    SkillsPoolSkillRepositoryProtocol,
):
    """Unified ORM ``SkillRepository`` — faithful prod port."""

    @inject
    def __init__(self, db: DatabasePlugin):
        from agentclaw.community.core.models import Skill, SkillSet, SkillSetSkill

        self._db = db
        self.Skill = Skill
        self.SkillSet = SkillSet
        self.SkillSetSkill = SkillSetSkill

    def create(self, skill_data: dict) -> dict:
        with self._db.orm_session() as db:
            if skill_data.get("source_type") == "upload":
                verify_runtime_binding_for_write(
                    db, bot_id=skill_data.get("bolt_id") or "default",
                    entity_id=_format_user_id(skill_data.get("user_id")) or "",
                )
            tags = skill_data.get("tags")
            risk_tags = skill_data.get("risk_tags")
            mcp_deps = skill_data.get("mcp_dependencies")
            skill = self.Skill(
                name=skill_data["name"],
                description=skill_data.get("description"),
                git_path=skill_data.get("git_path"),
                category=skill_data.get("category"),
                tags=json.dumps(tags)
                if isinstance(tags, (list, dict))
                else tags,
                input_schema=skill_data.get("input_schema"),
                output_schema=skill_data.get("output_schema"),
                is_public=skill_data.get("is_public", True),
                is_builtin=skill_data.get("is_builtin", False),
                user_id=_normalize_user_id(skill_data.get("user_id")),
                risk_tags=json.dumps(risk_tags)
                if isinstance(risk_tags, (list, dict))
                else risk_tags,
                mcp_dependencies=json.dumps(mcp_deps)
                if isinstance(mcp_deps, (list, dict))
                else mcp_deps,
                bolt_id=skill_data.get("bolt_id")
                if skill_data.get("bolt_id")
                else "default",
                env=get_current_env(),
                status=skill_data.get("status", "DEVELOPING"),
                version=skill_data.get("version", 1),
                skill_uuid=skill_data.get("skill_uuid"),
                source_type=skill_data.get("source_type"),
                category_path=skill_data.get("category_path"),
                package_url=skill_data.get("package_url"),
                zip_url=skill_data.get("zip_url"),
            )
            db.add(skill)
            db.flush()
            new_id = str(skill.id)
        return self.get_by_id(new_id)

    def update(
        self, skill_id: str, skill_data: dict
    ) -> Optional[dict]:
        existing = self.get_by_id(skill_id)
        if not existing:
            return None

        def _j(v):
            return (
                json.dumps(v) if isinstance(v, (list, dict)) else v
            )

        tags = skill_data.get("tags", existing.get("tags"))
        input_schema = skill_data.get(
            "input_schema", existing.get("input_schema")
        )
        output_schema = skill_data.get(
            "output_schema", existing.get("output_schema")
        )
        mcp_dependencies = skill_data.get(
            "mcp_dependencies", existing.get("mcp_dependencies")
        )
        risk_tags = skill_data.get(
            "risk_tags", existing.get("risk_tags")
        )
        values = {
            self.Skill.name: skill_data.get("name", existing["name"]),
            self.Skill.description: skill_data.get(
                "description", existing.get("description")
            ),
            self.Skill.git_path: skill_data.get(
                "git_path", existing.get("git_path")
            ),
            self.Skill.category: skill_data.get(
                "category", existing.get("category")
            ),
            self.Skill.tags: _j(tags),
            self.Skill.input_schema: _j(input_schema),
            self.Skill.output_schema: _j(output_schema),
            self.Skill.is_public: skill_data.get(
                "is_public", existing.get("is_public", True)
            ),
            self.Skill.user_id: _normalize_user_id(
                skill_data.get("user_id", existing.get("user_id"))
            ),
            self.Skill.status: skill_data.get(
                "status", existing.get("status")
            ),
            self.Skill.version: skill_data.get(
                "version", existing.get("version")
            ),
            self.Skill.skill_uuid: existing.get("skill_uuid"),
            self.Skill.source_type: skill_data.get(
                "source_type", existing.get("source_type")
            ),
            self.Skill.category_path: skill_data.get(
                "category_path", existing.get("category_path")
            ),
            self.Skill.package_url: skill_data.get(
                "package_url", existing.get("package_url")
            ),
            self.Skill.zip_url: skill_data.get(
                "zip_url", existing.get("zip_url")
            ),
            self.Skill.mcp_dependencies: _j(mcp_dependencies),
            self.Skill.risk_tags: _j(risk_tags),
            self.Skill.gmt_modified: func.now(),
        }
        with self._db.orm_session() as db:
            db.query(self.Skill).filter(
                self.Skill.id == int(skill_id),
                self.Skill.env == get_current_env(),
            ).update(values, synchronize_session=False)
        return self.get_by_id(skill_id)

    def delete(self, skill_id: str) -> bool:
        """Delete one unreferenced Skill, or fail closed."""
        with self._db.transactional_orm_session() as db:
            skill = (
                db.query(self.Skill)
                .filter(
                    self.Skill.id == int(skill_id),
                    self.Skill.env == get_current_env(),
                )
                .with_for_update()
                .one_or_none()
            )
            if skill is None:
                return False
            self._require_unreferenced_for_delete(db, skill)
            db.delete(skill)
            db.flush()
            return True

    def require_unreferenced_for_delete(self, skill_id: str) -> None:
        """Preflight external cleanup; ``delete`` repeats this under its lock."""
        with self._db.transactional_orm_session() as db:
            skill = (
                db.query(self.Skill)
                .filter(
                    self.Skill.id == int(skill_id),
                    self.Skill.env == get_current_env(),
                )
                .with_for_update()
                .one_or_none()
            )
            if skill is not None:
                self._require_unreferenced_for_delete(db, skill)

    def replace_bot_local_skill(
        self,
        *,
        skill_id: str,
        owner_id: str,
        bot_id: str,
        old_locator: str,
        new_locator: str,
        description: str,
    ) -> dict | None:
        """Update one Local Skill while preserving its canonical locator."""

        if old_locator != new_locator:
            raise ValueError("Local Skill replacement cannot change git_path")

        return self.reconcile_synced_local_skill(
            skill_id=skill_id, owner_id=owner_id, bot_id=bot_id,
            old_locator=old_locator, new_locator=new_locator, description=description,
        )

    def reconcile_synced_local_skill(
        self, *, skill_id: str, owner_id: str, bot_id: str,
        old_locator: str, new_locator: str, description: str,
    ) -> dict | None:
        """Bind an existing row to the factory-selected store after file sync."""
        with self._db.transactional_orm_session() as db:
            verify_runtime_binding_for_write(db, bot_id=bot_id, entity_id=owner_id)
            skill = (
                db.query(self.Skill)
                .filter(
                    self.Skill.id == int(skill_id),
                    self.Skill.env == get_current_env(),
                    self.Skill.user_id == _normalize_user_id(owner_id),
                    self.Skill.bolt_id == bot_id,
                    self.Skill.git_path == f"local://{old_locator}",
                )
                .with_for_update()
                .one_or_none()
            )
            if skill is None:
                return None
            if old_locator != new_locator:
                if new_locator.rsplit("/", 1)[-1] != skill.name:
                    raise ValueError("Synced Local Skill must retain its package name")
                skill.git_path = f"local://{new_locator}"
            skill.description = description
            skill.user_id = _normalize_user_id(owner_id)
            skill.gmt_modified = func.now()
            db.flush()
            result = _skill_to_dict(skill)
            return result

    def delete_bot_local_skill(
        self,
        *,
        skill_id: str,
        owner_id: str,
        bot_id: str,
    ) -> bool | None:
        """Atomically delete one inactive Local Skill and its scoped state."""
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion

        with self._db.transactional_orm_session() as db:
            verify_runtime_binding_for_write(db, bot_id=bot_id, entity_id=owner_id)
            skill = (
                db.query(self.Skill)
                .filter(
                    self.Skill.id == int(skill_id),
                    self.Skill.env == get_current_env(),
                    self.Skill.user_id == _normalize_user_id(owner_id),
                    self.Skill.bolt_id == bot_id,
                    self.Skill.git_path.like("local://%"),
                )
                .with_for_update()
                .one_or_none()
            )
            if skill is None:
                return None
            self._require_unreferenced_for_delete(db, skill)
            db.query(DefaultSkillsetSkillExclusion).filter(
                DefaultSkillsetSkillExclusion.user_id == _normalize_user_id(owner_id),
                DefaultSkillsetSkillExclusion.bot_id == bot_id,
                DefaultSkillsetSkillExclusion.skill_id == int(skill_id),
            ).delete(synchronize_session=False)
            db.delete(skill)
            db.flush()
            return True

    def check_skill_blocked_by_bot(
        self, name: str, env: Optional[str] = None
    ) -> list[str]:
        from agentclaw.community.core.models import SkillSetSkill

        effective_env = env or get_current_env()
        with self._db.orm_session() as db:
            rows = (
                db.query(self.SkillSet.bolt_id)
                .select_from(self.Skill)
                .join(
                    SkillSetSkill,
                    SkillSetSkill.skill_uuid == self.Skill.skill_uuid,
                )
                .join(
                    self.SkillSet,
                    self.SkillSet.id == SkillSetSkill.skill_set_id,
                )
                .filter(
                    self.Skill.name == name,
                    self.Skill.env == effective_env,
                    self.SkillSet.bolt_id.isnot(None),
                    self.SkillSet.bolt_id != "default",
                )
                .distinct()
                .all()
            )
            return [r[0] for r in rows]

    def delete_by_name_with_cascade(
        self, name: str, env: Optional[str] = None
    ) -> dict:
        effective_env = env or get_current_env()
        with self._db.transactional_orm_session() as db:
            skills = (
                db.query(self.Skill)
                .filter(
                    self.Skill.name == name,
                    self.Skill.env == effective_env,
                )
                .order_by(self.Skill.id)
                .with_for_update()
                .all()
            )
            for skill in skills:
                self._require_unreferenced_for_delete(
                    db, skill, env=effective_env
                )
            for skill in skills:
                db.delete(skill)
            db.flush()

        return {
            "deleted_skill_count": len(skills),
            "cleaned_set_skill": 0,
            "cleaned_member": 0,
        }

    def update_risk_tags(
        self, skill_id: str, risk_tags: list
    ) -> Optional[dict]:
        with self._db.orm_session() as db:
            db.query(self.Skill).filter(
                self.Skill.id == int(skill_id),
                self.Skill.env == get_current_env(),
            ).update(
                {
                    self.Skill.risk_tags: json.dumps(risk_tags)
                    if risk_tags
                    else None,
                    self.Skill.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )
        return self.get_by_id(skill_id)

    def update_mcp_dependencies(
        self, skill_id: str, mcp_dependencies: list
    ) -> Optional[dict]:
        with self._db.orm_session() as db:
            db.query(self.Skill).filter(
                self.Skill.id == int(skill_id),
                self.Skill.env == get_current_env(),
            ).update(
                {
                    self.Skill.mcp_dependencies: json.dumps(
                        mcp_dependencies
                    )
                    if mcp_dependencies
                    else None,
                    self.Skill.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )
        return self.get_by_id(skill_id)

    def delete_by_bot_id(self, bot_id: str, owner_id: str) -> int:
        env = get_current_env()
        with self._db.transactional_orm_session() as db:
            skills = (
                db.query(self.Skill)
                .filter(
                    self.Skill.bolt_id == bot_id,
                    self.Skill.user_id == _normalize_user_id(owner_id),
                    self.Skill.env == env,
                )
                .order_by(self.Skill.id)
                .with_for_update()
                .all()
            )
            for skill in skills:
                self._require_unreferenced_for_delete(db, skill, env=env)
            for skill in skills:
                db.delete(skill)
            db.flush()
            return len(skills)
