"""Default Set exclusions and user MCP lookup."""

from __future__ import annotations

from typing import List

from sqlalchemy import func, or_

from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()


from .skill_row_format import (
    _normalize_user_id, _mcp_assoc_to_dict,
)


class SkillSetExclusions:
    def add_default_mcp_exclusion(
        self,
        user_id: str,
        bot_id: str,
        skill_set_id: int,
        server_code: str,
    ) -> bool:
        """The only S4 upsert — prod INSERT ... ON DUPLICATE KEY
        UPDATE on uk_user_bot_skillset_mcp."""
        # DefaultSkillsetMcpExclusion is a shared SQLAlchemy ``Base``
        # declarative model with __tablename__ =
        # "ac_default_skillset_mcp_exclusion" and the genuine unique
        # Index uk_user_bot_skillset_mcp — it maps to the real table
        # and emits a valid INSERT/upsert on OceanBase as well as
        # SQLite. It is owned by the skill_center domain.
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion

        with self._db.orm_session() as db:
            # Dialect branch (not mode branch): both arms perform the
            # same atomic INSERT-or-update on the
            # ``uk_user_bot_skillset_mcp`` unique key; SQLAlchemy
            # exposes ON CONFLICT / ON DUPLICATE KEY through two
            # dialect-specific ``insert()`` constructs with no
            # portable single-statement equivalent. Dispatch on
            # ``dialect.name``, not runtime mode — the only
            # sanctioned dialect branch under the unified-repo rule.
            #
            # TODO(repo-unify): collapse via a shared atomic_upsert
            # helper in ``plugins/_sql_helpers.py``.
            dialect = db.get_bind().dialect.name
            table = DefaultSkillsetMcpExclusion.__table__
            values = {
                "avernet_tenant": get_current_avernet_tenant(),
                "user_id": user_id,
                "bot_id": bot_id,
                "skill_set_id": skill_set_id,
                "server_code": server_code,
            }
            if dialect == "sqlite":
                from sqlalchemy.dialects.sqlite import (
                    insert as _insert,
                )

                stmt = _insert(table).values(
                    excluded_at=func.now(),
                    gmt_create=func.now(),
                    gmt_modified=func.now(),
                    **values,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=[
                        "avernet_tenant",
                        "user_id",
                        "bot_id",
                        "skill_set_id",
                        "server_code",
                    ],
                    set_={
                        "excluded_at": func.now(),
                        "gmt_modified": func.now(),
                    },
                )
                result = db.execute(stmt)
            else:
                from sqlalchemy.dialects.mysql import (
                    insert as _insert,
                )

                stmt = _insert(table).values(
                    excluded_at=func.now(),
                    gmt_create=func.now(),
                    gmt_modified=func.now(),
                    **values,
                )
                stmt = stmt.on_duplicate_key_update(
                    excluded_at=func.now(),
                    gmt_modified=func.now(),
                )
                result = db.execute(stmt)
            return result.rowcount > 0

    def remove_default_mcp_exclusion(
        self,
        user_id: str,
        bot_id: str,
        skill_set_id: int,
        server_code: str,
    ) -> bool:
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion

        with self._db.orm_session() as db:
            rowcount = (
                db.query(DefaultSkillsetMcpExclusion)
                .filter(
                    DefaultSkillsetMcpExclusion.user_id == user_id,
                    DefaultSkillsetMcpExclusion.bot_id == bot_id,
                    DefaultSkillsetMcpExclusion.skill_set_id
                    == skill_set_id,
                    DefaultSkillsetMcpExclusion.server_code
                    == server_code,
                )
                .delete(synchronize_session=False)
            )
            return rowcount > 0

    def get_excluded_mcps(
        self, user_id: str, bot_id: str, skill_set_id: int
    ) -> list:
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion

        with self._db.orm_session() as db:
            rows = (
                db.query(DefaultSkillsetMcpExclusion.server_code)
                .filter(
                    DefaultSkillsetMcpExclusion.user_id == user_id,
                    DefaultSkillsetMcpExclusion.bot_id == bot_id,
                    DefaultSkillsetMcpExclusion.skill_set_id
                    == skill_set_id,
                )
                .all()
            )
            return [r[0] for r in rows]

    def get_all_excluded_mcps(
        self, user_id: str, bot_id: str
    ) -> list:
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion

        with self._db.orm_session() as db:
            rows = (
                db.query(DefaultSkillsetMcpExclusion.server_code)
                .filter(
                    DefaultSkillsetMcpExclusion.user_id == user_id,
                    DefaultSkillsetMcpExclusion.bot_id == bot_id,
                )
                .all()
            )
            return [r[0] for r in rows]

    # ------------------------------------------------------------------
    # Default skill-set skill exclusion
    # (mirrors add/remove/get_excluded_mcps above, but for skills)
    # ------------------------------------------------------------------

    def add_default_skill_exclusion(
        self,
        user_id: str,
        bot_id: str,
        skill_set_id: int,
        skill_id: int,
    ) -> bool:
        """Upsert a skill exclusion for a default skill set.

        On duplicate (uk_user_bot_skillset_skill) the row is updated
        with a new ``excluded_at`` / ``gmt_modified`` timestamp.
        """
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion

        with self._db.orm_session() as db:
            dialect = db.get_bind().dialect.name
            table = DefaultSkillsetSkillExclusion.__table__
            values = {
                "avernet_tenant": get_current_avernet_tenant(),
                "user_id": user_id,
                "bot_id": bot_id,
                "skill_set_id": skill_set_id,
                "skill_id": skill_id,
            }
            if dialect == "sqlite":
                from sqlalchemy.dialects.sqlite import (
                    insert as _insert,
                )

                stmt = _insert(table).values(
                    excluded_at=func.now(),
                    gmt_create=func.now(),
                    gmt_modified=func.now(),
                    **values,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=[
                        "avernet_tenant",
                        "user_id",
                        "bot_id",
                        "skill_set_id",
                        "skill_id",
                    ],
                    set_={
                        "excluded_at": func.now(),
                        "gmt_modified": func.now(),
                    },
                )
                result = db.execute(stmt)
            else:
                from sqlalchemy.dialects.mysql import (
                    insert as _insert,
                )

                stmt = _insert(table).values(
                    excluded_at=func.now(),
                    gmt_create=func.now(),
                    gmt_modified=func.now(),
                    **values,
                )
                stmt = stmt.on_duplicate_key_update(
                    excluded_at=func.now(),
                    gmt_modified=func.now(),
                )
                result = db.execute(stmt)
            return result.rowcount > 0

    def remove_default_skill_exclusion(
        self,
        user_id: str,
        bot_id: str,
        skill_set_id: int,
        skill_id: int,
    ) -> bool:
        """Delete a skill exclusion row (used for rollback)."""
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion

        with self._db.orm_session() as db:
            rowcount = (
                db.query(DefaultSkillsetSkillExclusion)
                .filter(
                    DefaultSkillsetSkillExclusion.user_id == user_id,
                    DefaultSkillsetSkillExclusion.bot_id == bot_id,
                    DefaultSkillsetSkillExclusion.skill_set_id
                    == skill_set_id,
                    DefaultSkillsetSkillExclusion.skill_id
                    == skill_id,
                )
                .delete(synchronize_session=False)
            )
            return rowcount > 0

    def remove_all_default_skill_exclusions(
        self, user_id: str, bot_id: str, skill_id: int
    ) -> bool:
        """Clear stale exclusions left behind by a former default SkillSet."""
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion

        with self._db.orm_session() as db:
            rowcount = (
                db.query(DefaultSkillsetSkillExclusion)
                .filter(
                    DefaultSkillsetSkillExclusion.user_id == user_id,
                    DefaultSkillsetSkillExclusion.bot_id == bot_id,
                    DefaultSkillsetSkillExclusion.skill_id == skill_id,
                )
                .delete(synchronize_session=False)
            )
            return rowcount > 0

    def get_excluded_skills(
        self, user_id: str, bot_id: str, skill_set_id: int
    ) -> list:
        """Return skill_id list excluded by (user, bot, skill_set)."""
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion

        with self._db.orm_session() as db:
            rows = (
                db.query(DefaultSkillsetSkillExclusion.skill_id)
                .filter(
                    DefaultSkillsetSkillExclusion.user_id == user_id,
                    DefaultSkillsetSkillExclusion.bot_id == bot_id,
                    DefaultSkillsetSkillExclusion.skill_set_id
                    == skill_set_id,
                )
                .all()
            )
            return [r[0] for r in rows]

    def get_all_excluded_skills(
        self, user_id: str, bot_id: str
    ) -> list:
        """Return skill_id list excluded by (user, bot) across all
        default skill sets."""
        from agentclaw.community.core.skill_center.orm import DefaultSkillsetSkillExclusion

        with self._db.orm_session() as db:
            rows = (
                db.query(DefaultSkillsetSkillExclusion.skill_id)
                .filter(
                    DefaultSkillsetSkillExclusion.user_id == user_id,
                    DefaultSkillsetSkillExclusion.bot_id == bot_id,
                )
                .all()
            )
            return [r[0] for r in rows]

    def get_all_user_mcps(self, user_id: str) -> List[dict]:
        with self._db.orm_session() as db:
            rows = (
                db.query(self.SkillSetMCPServer)
                .filter(
                    self.SkillSetMCPServer.user_id
                    == _normalize_user_id(user_id),
                    or_(
                        self.SkillSetMCPServer.env
                        == get_current_env(),
                        self.SkillSetMCPServer.env.is_(None),
                    ),
                )
                .order_by(self.SkillSetMCPServer.gmt_modified.desc())
                .all()
            )
            seen = set()
            unique = []
            for m in rows:
                if m.server_code not in seen:
                    seen.add(m.server_code)
                    unique.append(_mcp_assoc_to_dict(m))
            return unique
