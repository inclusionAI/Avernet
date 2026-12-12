"""Bot-facing Skill catalog and installation queries."""

from __future__ import annotations

from collections.abc import Iterable
from typing import List, Optional

from sqlalchemy import and_, func, or_

from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()


from .skill_row_format import (
    _normalize_user_id, _skill_to_dict,
)


class SkillCatalogQueries:
    def get_by_id(self, skill_id: str) -> Optional[dict]:
        with self._db.orm_session() as db:
            s = (
                db.query(self.Skill)
                .filter(
                    self.Skill.id == int(skill_id),
                    self.Skill.env == get_current_env(),
                )
                .first()
            )
            return _skill_to_dict(s) if s else None

    def get_by_ids(self, skill_ids: frozenset[int]) -> dict[int, dict]:
        with self._db.orm_session() as db:
            rows = db.query(self.Skill).filter(
                self.Skill.id.in_(skill_ids), self.Skill.env == get_current_env(),
            )
            return {int(row.id): _skill_to_dict(row) for row in rows}

    def get_by_uuid(
        self, skill_uuid: str, env: str | None = None
    ) -> Optional[dict]:
        env = env or get_current_env()
        with self._db.orm_session() as db:
            s = (
                db.query(self.Skill)
                .filter(
                    self.Skill.skill_uuid == skill_uuid,
                    self.Skill.env == env,
                    self.Skill.status == "PUBLISHED",
                )
                .first()
            )
            return _skill_to_dict(s) if s else None

    def get_by_git_path(self, git_path: str) -> Optional[dict]:
        with self._db.orm_session() as db:
            s = (
                db.query(self.Skill)
                .filter(
                    self.Skill.git_path == git_path,
                    self.Skill.env == get_current_env(),
                )
                .first()
            )
            return _skill_to_dict(s) if s else None

    def list_center_by_name(self, name: str) -> List[dict]:
        with self._db.orm_session() as db:
            rows = (
                db.query(self.Skill)
                .filter(
                    self.Skill.name == name,
                    self.Skill.git_path.like("center://%"),
                    self.Skill.offline_at.is_(None),
                    self.Skill.env == get_current_env(),
                )
                .order_by(self.Skill.id)
                .all()
            )
            return [_skill_to_dict(row) for row in rows]

    def get_by_link_name(
        self, link_name: str, bolt_id: Optional[str] = None
    ) -> Optional[dict]:
        # prod: WHERE REPLACE(SUBSTRING(git_path,7),'/','_') = %s AND env=%s
        with self._db.orm_session() as db:
            git_expr = func.replace(
                func.substr(self.Skill.git_path, 7), "/", "_"
            )
            query = db.query(self.Skill).filter(
                git_expr == link_name,
                self.Skill.env == get_current_env(),
            )
            if bolt_id:
                query = query.filter(
                    or_(
                        self.Skill.bolt_id == bolt_id,
                        self.Skill.bolt_id.is_(None),
                    )
                )
            s = query.limit(1).first()
            if s:
                d = _skill_to_dict(s)
                d["link_name"] = link_name
                return d
            return None

    def get_by_name_global(
        self, name: str, user_id: Optional[str] = None
    ) -> Optional[dict]:
        from agentclaw.community.plugin_api.models import BotModel

        with self._db.orm_session() as db:
            query = (
                db.query(self.Skill)
                .outerjoin(
                    BotModel,
                    and_(
                        self.Skill.bolt_id == BotModel.bot_id,
                        self.Skill.env == BotModel.env,
                    ),
                )
                .filter(
                    self.Skill.name == name,
                    self.Skill.env == get_current_env(),
                    or_(
                        BotModel.is_delete == 0,
                        BotModel.is_delete.is_(None),
                    ),
                )
            )
            if user_id:
                query = query.filter(
                    self.Skill.user_id == _normalize_user_id(user_id)
                )
            s = query.limit(1).first()
            return _skill_to_dict(s) if s else None

    def get_published_ids_by_names(
        self,
        names: list[str],
        env: Optional[str] = None,
        category_path: Optional[str] = None,
    ) -> dict[str, dict]:
        # NOTE (prod-bug surfaced, not reproduced): the prod twin had
        # a ``while cursor.fetchone(): pass`` *inside* the row loop
        # that drained all remaining rows on the first iteration, so
        # prod silently returned only the FIRST matching name. A
        # faithful ORM port cannot sanely reproduce a cursor-drain
        # bug; this returns the full {name: skill} map. Flagged in
        # the PR body — callers must tolerate >1 result (the correct
        # behavior). Same class of latent prod bug as get_by_uuid's
        # category_path column-index drift.
        if not names:
            return {}
        effective_env = env or get_current_env()
        with self._db.orm_session() as db:
            query = db.query(self.Skill).filter(
                self.Skill.name.in_(names),
                self.Skill.env == effective_env,
                self.Skill.status == "PUBLISHED",
            )
            if category_path:
                query = query.filter(
                    func.concat("/", category_path, "/").like(
                        func.concat(self.Skill.category_path, "%")
                    )
                )
            return {r.name: _skill_to_dict(r) for r in query.all()}

    def get_by_name_global_include_deleted(
        self, name: str, user_id: Optional[str] = None
    ) -> Optional[dict]:
        with self._db.orm_session() as db:
            query = db.query(self.Skill).filter(
                self.Skill.name == name,
                self.Skill.env == get_current_env(),
            )
            if user_id:
                query = query.filter(
                    self.Skill.user_id == _normalize_user_id(user_id)
                )
            s = query.limit(1).first()
            return _skill_to_dict(s) if s else None

    def list_skills(
        self,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = "default",
        env: Optional[str] = None,
    ) -> List[dict]:
        with self._db.orm_session() as db:
            query = db.query(self.Skill).filter(
                self.Skill.env == (env or get_current_env())
            )
            if user_id:
                query = query.filter(
                    self.Skill.user_id == _normalize_user_id(user_id)
                )
            if bolt_id is not None:
                effective_bolt_id = bolt_id if bolt_id else "default"
                query = query.filter(
                    or_(
                        self.Skill.bolt_id == effective_bolt_id,
                        self.Skill.bolt_id.is_(None),
                    )
                )
            query = query.order_by(self.Skill.gmt_created.desc())
            return [_skill_to_dict(s) for s in query.all()]

    def get_bot_local_by_name(
        self,
        *,
        bot_id: str,
        name: str,
        user_id: str | None = None,
    ) -> dict | None:
        """精确命中 Bot-owned local 行，禁止回退到 ``bolt_id IS NULL``。"""

        with self._db.orm_session() as db:
            query = db.query(self.Skill).filter(
                self.Skill.env == get_current_env(),
                self.Skill.bolt_id == bot_id,
                self.Skill.name == name,
                self.Skill.git_path.like("local://%"),
            )
            if user_id is not None:
                query = query.filter(
                    self.Skill.user_id == _normalize_user_id(user_id)
                )
            row = query.order_by(self.Skill.gmt_created.desc()).first()
            return _skill_to_dict(row) if row is not None else None

    def list_bot_local_by_name(self, *, bot_id: str, name: str) -> list[dict]:
        """Return all exact same-name Local rows; never hide legacy duplicates."""
        with self._db.orm_session() as db:
            rows = (
                db.query(self.Skill)
                .filter(
                    self.Skill.env == get_current_env(),
                    self.Skill.bolt_id == bot_id,
                    self.Skill.name == name,
                    self.Skill.git_path.like("local://%"),
                )
                .order_by(self.Skill.id.asc())
                .all()
            )
            return [_skill_to_dict(row) for row in rows]

    def get_bot_local_by_locator(
        self, *, bot_id: str, user_id: str, locator: str
    ) -> dict | None:
        with self._db.orm_session() as db:
            row = db.query(self.Skill).filter(
                self.Skill.env == get_current_env(),
                self.Skill.bolt_id == bot_id,
                self.Skill.user_id == _normalize_user_id(user_id),
                self.Skill.git_path == f"local://{locator}",
            ).one_or_none()
            return _skill_to_dict(row) if row is not None else None

    @staticmethod
    def _public_bot_skill(row, active: bool) -> dict:
        data = _skill_to_dict(row)
        data["active"] = bool(active)
        return data

    def list_bot_skills(
        self,
        *,
        bot_id: str,
        user_id: str,
        skill_set_member_ids: Iterable[int],
        page: int,
        page_size: int,
        active: bool | None,
        keyword: str | None,
        source: str | None = None,
    ) -> tuple[int, list[dict]]:
        """Page every Skill one Bot reaches, by desired active state.

        A Bot reaches a Skill three ways, and this answers for all of them: it
        owns the row outright (``bolt_id``/``user_id``, which is every
        ``local://`` asset it ever uploaded); one of its SkillSets bridges a
        shared ``git://``/``center://`` asset to it; or it activated such an
        asset directly, which writes an Installation row and nothing else.
        ``skill_set_member_ids`` carries the second already resolved — the
        SkillSet control plane owns which Sets a Bot has and which Default
        members its owner excluded, and this method deliberately does not
        re-derive either.

        ``active`` is read from the Installation fact alone, so the answer
        holds while the Bot is offline and cannot drift from what an
        activate/deactivate command wrote.
        """
        from agentclaw.community.core.models.skill import BotSkillInstallation

        member_ids = {int(value) for value in skill_set_member_ids}
        with self._db.orm_session() as db:
            installed = (
                db.query(BotSkillInstallation.id)
                .filter(
                    BotSkillInstallation.avernet_tenant
                    == get_current_avernet_tenant(),
                    BotSkillInstallation.env == get_current_env(),
                    BotSkillInstallation.owner_id == _normalize_user_id(user_id),
                    BotSkillInstallation.bot_id == bot_id,
                    BotSkillInstallation.skill_id == self.Skill.id,
                )
                .exists()
            )
            owned = and_(
                self.Skill.bolt_id == bot_id,
                self.Skill.user_id == _normalize_user_id(user_id),
            )
            query = db.query(self.Skill, installed.label("active")).filter(
                self.Skill.env == get_current_env()
            )
            if source == "LOCAL":
                # A Local upload is an exact owner+Bot row. Do not let a
                # shared Direct/SkillSet asset enter this legacy-compatible
                # collection merely because it is currently installed.
                query = query.filter(owned, self.Skill.git_path.like("local://%"))
            else:
                # Three ways, not two. A shared Skill the Bot activated directly
                # belongs to no SkillSet and carries another owner's ``bolt_id``,
                # so neither of the first two predicates finds it — yet
                # ``list_bot_installed_assets`` puts it in the runtime projection,
                # so leaving it out would hide a Skill the Bot is running.
                reachable = [owned, installed]
                if member_ids:
                    reachable.append(self.Skill.id.in_(member_ids))
                query = query.filter(or_(*reachable))
            if keyword and keyword.strip():
                term = f"%{keyword.strip().lower()}%"
                query = query.filter(
                    or_(
                        func.lower(self.Skill.name).like(term),
                        func.lower(func.coalesce(self.Skill.description, "")).like(
                            term
                        ),
                    )
                )
            if active is not None:
                query = query.filter(installed == active)
            total = query.count()
            rows = (
                query.order_by(self.Skill.gmt_modified.desc(), self.Skill.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            return total, [
                self._public_bot_skill(row, is_active) for row, is_active in rows
            ]

    def get_bot_local_skill(
        self, *, skill_id: str, bot_id: str, user_id: str
    ) -> dict | None:
        """Return one exact Bot-owned ``local://`` row or no row."""
        from agentclaw.community.core.models.skill import BotSkillInstallation

        with self._db.orm_session() as db:
            installed = (
                db.query(BotSkillInstallation.id)
                .filter(
                    BotSkillInstallation.avernet_tenant
                    == get_current_avernet_tenant(),
                    BotSkillInstallation.env == get_current_env(),
                    BotSkillInstallation.owner_id == _normalize_user_id(user_id),
                    BotSkillInstallation.bot_id == bot_id,
                    BotSkillInstallation.skill_id == self.Skill.id,
                )
                .exists()
            )
            row = (
                db.query(self.Skill, installed.label("active"))
                .filter(
                    self.Skill.id == int(skill_id),
                    self.Skill.env == get_current_env(),
                    self.Skill.bolt_id == bot_id,
                    self.Skill.user_id == _normalize_user_id(user_id),
                    self.Skill.git_path.like("local://%"),
                )
                .one_or_none()
            )
            return self._public_bot_skill(*row) if row else None

    def list_bot_installed_skills(
        self, *, env: str, owner_id: str, bot_id: str
    ) -> list[dict]:
        """Return assets selected by the active-only Installation fact."""
        from agentclaw.community.core.models.skill import BotSkillInstallation

        with self._db.orm_session() as db:
            rows = (
                db.query(self.Skill)
                .join(
                    BotSkillInstallation,
                    BotSkillInstallation.skill_id == self.Skill.id,
                )
                .filter(
                    BotSkillInstallation.avernet_tenant
                    == get_current_avernet_tenant(),
                    BotSkillInstallation.env == env,
                    BotSkillInstallation.owner_id == _normalize_user_id(owner_id),
                    BotSkillInstallation.bot_id == bot_id,
                    self.Skill.env == env,
                )
                .order_by(self.Skill.id)
                .all()
            )
            return [_skill_to_dict(row) for row in rows]

    def list_bot_local_assets(
        self,
        *,
        env: str,
        owner_id: str,
        bot_id: str,
    ):
        """列出精确 Bot 范围内的全部 local 来源行，不包含全局记录。"""

        from agentclaw.community.core.skills_pool.models import (
            RegisteredSkillAsset,
        )

        with self._db.orm_session() as db:
            rows = (
                db.query(self.Skill)
                .filter(
                    self.Skill.env == env,
                    self.Skill.user_id == _normalize_user_id(owner_id),
                    self.Skill.bolt_id == bot_id,
                    self.Skill.git_path.like("local://%"),
                )
                .order_by(self.Skill.id)
                .all()
            )
            return [
                RegisteredSkillAsset(
                    skill_id=row.id,
                    name=row.name,
                    git_path=row.git_path,
                    skill_uuid=getattr(row, "skill_uuid", None),
                    sc_version_number=getattr(row, "sc_version_number", None),
                    mcp_dependencies=tuple(_skill_to_dict(row).get("mcp_dependencies") or ()),
                )
                for row in rows
            ]

    def list_bot_installed_assets(
        self,
        *,
        env: str,
        bot_id: str,
        owner_id: str,
    ):
        """The Installation→``ac_skill`` join, shaped for the runtime boundary.

        The reader's only backing read: a Skill is active because an
        Installation row says so — no Set walk, no exclusion read, no engine
        filter. The flush has already folded Set configuration into those
        rows.
        """

        from agentclaw.community.core.skills_pool.models import (
            RegisteredSkillAsset,
        )

        seen: set[int] = set()
        assets: list[RegisteredSkillAsset] = []
        for row in self.list_bot_installed_skills(
            env=env, owner_id=owner_id, bot_id=bot_id
        ):
            skill_id = int(row["id"])
            git_path = str(row.get("git_path") or "")
            if not git_path or skill_id in seen:
                continue
            seen.add(skill_id)
            assets.append(
                RegisteredSkillAsset(
                    skill_id=skill_id,
                    name=str(row["name"]),
                    git_path=git_path,
                    skill_uuid=(
                        str(row["skill_uuid"]) if row.get("skill_uuid") else None
                    ),
                    sc_version_number=(
                        str(row["sc_version_number"])
                        if row.get("sc_version_number") is not None
                        else None
                    ),
                    mcp_dependencies=tuple(row.get("mcp_dependencies") or ()),
                )
            )
        return assets

    def list_skill_set_references(
        self,
        skill_id: str,
        skill_uuid: str | None = None,
    ) -> list[dict]:
        """List live SkillSet associations, regardless of activation state."""
        from agentclaw.community.core.models import SkillSetSkill

        identity_filter = SkillSetSkill.skill_id == int(skill_id)
        if skill_uuid:
            identity_filter = or_(
                identity_filter,
                SkillSetSkill.skill_uuid == skill_uuid,
            )
        with self._db.orm_session() as db:
            rows = (
                db.query(SkillSetSkill.skill_set_id)
                .join(
                    self.SkillSet,
                    SkillSetSkill.skill_set_id == self.SkillSet.id,
                )
                .filter(
                    identity_filter,
                    SkillSetSkill.env == get_current_env(),
                    or_(
                        self.SkillSet.env == get_current_env(),
                        self.SkillSet.env.is_(None),
                    ),
                )
                .distinct()
                .order_by(SkillSetSkill.skill_set_id)
                .all()
            )
            return [{"skill_set_id": str(row[0])} for row in rows]

    def get_active_skills_by_bot(
        self,
        bot_id: str,
        entity_type: str,
        owner_id: str,
        env: str | None = None,
    ) -> list[dict]:
        from agentclaw.community.core.models import SkillSetSkill

        env = env or get_current_env()
        with self._db.orm_session() as db:
            rows = (
                db.query(
                    self.Skill.id,
                    self.Skill.name,
                    self.Skill.git_path,
                )
                .join(
                    SkillSetSkill,
                    self.Skill.id == SkillSetSkill.skill_id,
                )
                .join(
                    self.SkillSet,
                    SkillSetSkill.skill_set_id == self.SkillSet.id,
                )
                .filter(
                    self.SkillSet.bolt_id == bot_id,
                    self.SkillSet.is_active == True,  # noqa: E712
                    self.Skill.env == env,
                    SkillSetSkill.env == env,
                    self.SkillSet.env == env,
                )
                .order_by(SkillSetSkill.gmt_created)
                .all()
            )
            results = []
            for r in rows:
                git_path = r[2]
                if git_path and git_path.startswith("git://"):
                    link_name = git_path[6:].replace("/", "_")
                else:
                    link_name = r[1].replace("/", "_")
                results.append(
                    {
                        "id": str(r[0]),
                        "name": r[1],
                        "git_path": git_path,
                        "link_name": link_name,
                    }
                )
            return results

    def list_git_skills_with_order(
        self, orderby: Optional[str] = None
    ) -> list[dict]:
        from agentclaw.community.core.models import SkillSetSkill

        env = get_current_env()
        with self._db.orm_session() as db:
            git_filter = or_(
                self.Skill.git_path.like("git://%"),
                self.Skill.git_path.like("center://%"),
            )
            if orderby == "hotest":
                use_count = func.count(SkillSetSkill.skill_id)
                rows = (
                    db.query(self.Skill, use_count.label("uc"))
                    .outerjoin(
                        SkillSetSkill,
                        and_(
                            self.Skill.id == SkillSetSkill.skill_id,
                            self.Skill.env == SkillSetSkill.env,
                        ),
                    )
                    .filter(self.Skill.env == env, git_filter)
                    .group_by(self.Skill.id)
                    .order_by(
                        use_count.desc(),
                        self.Skill.gmt_created.desc(),
                    )
                    .all()
                )
                out = []
                for s, uc in rows:
                    d = _skill_to_dict(s)
                    d["use_count"] = int(uc) if uc is not None else 0
                    out.append(d)
                return out
            rows = (
                db.query(self.Skill)
                .filter(self.Skill.env == env, git_filter)
                .order_by(self.Skill.gmt_created.desc())
                .all()
            )
            out = []
            for s in rows:
                d = _skill_to_dict(s)
                d["use_count"] = 0
                out.append(d)
            return out

    def list_published_center_skills(self) -> list[dict]:
        with self._db.orm_session() as db:
            rows = (
                db.query(
                    self.Skill.id,
                    self.Skill.name,
                    self.Skill.skill_uuid,
                    self.Skill.git_path,
                    self.Skill.status,
                )
                .filter(
                    self.Skill.git_path.like("center://%"),
                    self.Skill.status == "PUBLISHED",
                    self.Skill.env == get_current_env(),
                )
                .all()
            )
            return [
                {
                    "id": r[0],
                    "name": r[1],
                    "skill_uuid": r[2],
                    "git_path": r[3],
                    "status": r[4],
                }
                for r in rows
            ]
