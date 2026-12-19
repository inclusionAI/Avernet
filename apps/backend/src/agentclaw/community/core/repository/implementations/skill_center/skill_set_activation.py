"""Legacy Set activation and lifecycle mutations."""

from __future__ import annotations

from typing import List, Optional

from sqlalchemy import func, or_

from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()


from .skill_row_format import (
    _normalize_user_id, _skill_set_to_dict,
)


class SkillSetActivation:
    def get_active_skill_set(
        self,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
    ) -> Optional[dict]:
        effective_bolt_id = bolt_id if bolt_id else "default"
        with self._db.orm_session() as db:
            query = db.query(self.SkillSet).filter(
                self.SkillSet.is_active == True,  # noqa: E712
                self.SkillSet.env == get_current_env(),
                self.SkillSet.bolt_id == effective_bolt_id,
            )
            if engine_type is not None:
                query = query.filter(
                    self.SkillSet.engine_type == engine_type
                )
            if user_id:
                query = query.filter(
                    self.SkillSet.user_id == _normalize_user_id(user_id)
                )
            else:
                query = query.filter(self.SkillSet.user_id.is_(None))
            ss = query.limit(1).first()
            return _skill_set_to_dict(ss) if ss else None

    def set_active_skill_set(
        self,
        skill_set_id: str,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
    ) -> bool:
        effective_bolt_id = bolt_id if bolt_id else "default"
        parsed = _normalize_user_id(user_id)
        with self._db.orm_session() as db:
            # Step 1: clear other active sets (exclude default)
            clear_q = db.query(self.SkillSet).filter(
                self.SkillSet.bolt_id == effective_bolt_id,
                or_(
                    self.SkillSet.env == get_current_env(),
                    self.SkillSet.env.is_(None),
                ),
                self.SkillSet.is_default == False,  # noqa: E712
            )
            if engine_type is not None:
                clear_q = clear_q.filter(
                    or_(
                        self.SkillSet.engine_type == engine_type,
                        self.SkillSet.engine_type.is_(None),
                    )
                )
            if user_id:
                clear_q = clear_q.filter(
                    self.SkillSet.user_id == parsed
                )
            else:
                clear_q = clear_q.filter(
                    self.SkillSet.user_id.is_(None)
                )
            clear_q.update(
                {
                    self.SkillSet.is_active: 0,
                    self.SkillSet.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )

            # Step 2: activate the target
            act_q = db.query(self.SkillSet).filter(
                self.SkillSet.id == int(skill_set_id),
                or_(
                    self.SkillSet.env == get_current_env(),
                    self.SkillSet.env.is_(None),
                ),
                self.SkillSet.is_default == False,  # noqa: E712
                self.SkillSet.bolt_id == effective_bolt_id,
            )
            if engine_type is not None:
                act_q = act_q.filter(
                    or_(
                        self.SkillSet.engine_type == engine_type,
                        self.SkillSet.engine_type.is_(None),
                    )
                )
            if user_id:
                act_q = act_q.filter(self.SkillSet.user_id == parsed)
            else:
                act_q = act_q.filter(
                    self.SkillSet.user_id.is_(None)
                )
            activated = act_q.update(
                {
                    self.SkillSet.is_active: 1,
                    self.SkillSet.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )
            return activated > 0

    def clear_active_skill_set(
        self,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
    ) -> bool:
        effective_bolt_id = bolt_id if bolt_id else "default"
        parsed = _normalize_user_id(user_id)
        with self._db.orm_session() as db:
            q = db.query(self.SkillSet).filter(
                self.SkillSet.bolt_id == effective_bolt_id,
                self.SkillSet.env == get_current_env(),
                self.SkillSet.is_default == False,  # noqa: E712
            )
            if engine_type is not None:
                q = q.filter(
                    self.SkillSet.engine_type == engine_type
                )
            if user_id:
                q = q.filter(self.SkillSet.user_id == parsed)
            else:
                q = q.filter(self.SkillSet.user_id.is_(None))
            q.update(
                {
                    self.SkillSet.is_active: 0,
                    self.SkillSet.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )
            return True

    def get_all_active_skill_sets(
        self,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
        default_skill_set_bolt_id: Optional[str] = None,
        default_skill_set_engine_type: Optional[str] = None,
    ) -> List[dict]:
        effective_bolt_id = bolt_id if bolt_id else "default"
        parsed = _normalize_user_id(user_id)
        active_sets = []
        with self._db.orm_session() as db:
            query = db.query(self.SkillSet).filter(
                self.SkillSet.is_active == True,  # noqa: E712
                self.SkillSet.is_default == False,  # noqa: E712
                self.SkillSet.env == get_current_env(),
                self.SkillSet.bolt_id == effective_bolt_id,
            )
            if engine_type is not None:
                query = query.filter(self.SkillSet.engine_type == engine_type)
            if user_id:
                query = query.filter(self.SkillSet.user_id == parsed)
            else:
                query = query.filter(self.SkillSet.user_id.is_(None))
            for ss in query.all():
                active_sets.append(_skill_set_to_dict(ss))

        effective_default_engine = (
            engine_type
            if default_skill_set_engine_type is None
            else default_skill_set_engine_type
        )
        default_set = None
        if (
            default_skill_set_bolt_id is None
            or effective_bolt_id == default_skill_set_bolt_id
        ):
            default_set = self.get_default(
                user_id=parsed if user_id is not None and bolt_id is not None else None,
                bolt_id=effective_bolt_id if user_id is not None and bolt_id is not None else None,
                engine_type=effective_default_engine,
            )
        if default_set:
            enabled = self._get_user_default_enabled(
                user_id, effective_bolt_id, engine_type=engine_type
            )
            if enabled is None or enabled == 1:
                active_sets.append(default_set)
        global_default = self.get_default(
            user_id=None,
            bolt_id=default_skill_set_bolt_id,
            engine_type=effective_default_engine,
        )
        if global_default and all(
            skill_set["id"] != global_default["id"] for skill_set in active_sets
        ):
            active_sets.append(global_default)
        return active_sets

    def get_all_active_skill_sets_for_env(
        self,
        *,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
        env: str,
        default_skill_set_bolt_id: Optional[str] = None,
        default_skill_set_engine_type: Optional[str] = None,
    ) -> List[dict]:
        effective_bolt_id = bolt_id if bolt_id else "default"
        parsed = _normalize_user_id(user_id)
        active_sets: list[dict] = []
        with self._db.orm_session() as db:
            query = db.query(self.SkillSet).filter(
                self.SkillSet.is_active == True,  # noqa: E712
                self.SkillSet.is_default == False,  # noqa: E712
                self.SkillSet.env == env,
                self.SkillSet.bolt_id == effective_bolt_id,
            )
            if engine_type is not None:
                query = query.filter(self.SkillSet.engine_type == engine_type)
            if user_id:
                query = query.filter(self.SkillSet.user_id == parsed)
            else:
                query = query.filter(self.SkillSet.user_id.is_(None))
            active_sets.extend(_skill_set_to_dict(ss) for ss in query.all())

        effective_default_engine = (
            engine_type
            if default_skill_set_engine_type is None
            else default_skill_set_engine_type
        )
        bot_default = None
        if (
            default_skill_set_bolt_id is None
            or effective_bolt_id == default_skill_set_bolt_id
        ):
            bot_default = self.get_default(
                user_id=parsed if user_id is not None and bolt_id is not None else None,
                bolt_id=effective_bolt_id if user_id is not None and bolt_id is not None else None,
                engine_type=effective_default_engine,
                env=env,
            )
        if bot_default:
            active_sets.append(bot_default)
        global_default = self.get_default(
            user_id=None,
            bolt_id=default_skill_set_bolt_id,
            engine_type=effective_default_engine,
            env=env,
        )
        if global_default and all(
            skill_set["id"] != global_default["id"] for skill_set in active_sets
        ):
            active_sets.append(global_default)
        return active_sets

    def _get_user_default_enabled(
        self,
        user_id: Optional[str],
        bolt_id: str,
        engine_type: Optional[str] = None,
    ) -> Optional[int]:
        # ac_user_default_skill_set is decommissioned — always None.
        return None

    def _set_user_default_enabled(
        self,
        user_id: Optional[str],
        bolt_id: str,
        is_enabled: int,
        engine_type: Optional[str] = None,
    ) -> bool:
        # ac_user_default_skill_set is decommissioned — no-op.
        return True

    def activate_skill_set(
        self,
        skill_set_id: str,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
    ) -> bool:
        effective_bolt_id = bolt_id if bolt_id else "default"
        parsed = _normalize_user_id(user_id)
        skill_set = self.get_by_id(skill_set_id)
        if skill_set and skill_set.get("is_default"):
            return self._set_user_default_enabled(
                user_id,
                effective_bolt_id,
                is_enabled=1,
                engine_type=engine_type,
            )
        with self._db.orm_session() as db:
            q = db.query(self.SkillSet).filter(
                self.SkillSet.id == int(skill_set_id),
                self.SkillSet.env == get_current_env(),
                self.SkillSet.is_default == False,  # noqa: E712
                or_(
                    self.SkillSet.bolt_id == effective_bolt_id,
                    self.SkillSet.bolt_id.is_(None),
                ),
            )
            if user_id:
                q = q.filter(self.SkillSet.user_id == parsed)
            else:
                q = q.filter(self.SkillSet.user_id.is_(None))
            affected = q.update(
                {
                    self.SkillSet.is_active: 1,
                    self.SkillSet.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )
            return affected > 0

    def deactivate_skill_set(
        self,
        skill_set_id: str,
        user_id: Optional[str] = None,
        bolt_id: Optional[str] = None,
        engine_type: Optional[str] = None,
    ) -> bool:
        effective_bolt_id = bolt_id if bolt_id else "default"
        parsed = _normalize_user_id(user_id)
        skill_set = self.get_by_id(skill_set_id)
        if skill_set and skill_set.get("is_default"):
            return self._set_user_default_enabled(
                user_id,
                effective_bolt_id,
                is_enabled=0,
                engine_type=engine_type,
            )
        with self._db.orm_session() as db:
            q = db.query(self.SkillSet).filter(
                self.SkillSet.id == int(skill_set_id),
                self.SkillSet.env == get_current_env(),
                self.SkillSet.is_default == False,  # noqa: E712
                or_(
                    self.SkillSet.bolt_id == effective_bolt_id,
                    self.SkillSet.bolt_id.is_(None),
                ),
            )
            if user_id:
                q = q.filter(self.SkillSet.user_id == parsed)
            else:
                q = q.filter(self.SkillSet.user_id.is_(None))
            affected = q.update(
                {
                    self.SkillSet.is_active: 0,
                    self.SkillSet.gmt_modified: func.now(),
                },
                synchronize_session=False,
            )
            return affected > 0

    def activate_default_skillset(self) -> int:
        with self._db.orm_session() as db:
            return (
                db.query(self.SkillSet)
                .filter(
                    self.SkillSet.is_default == True,  # noqa: E712
                    self.SkillSet.env == get_current_env(),
                )
                .update(
                    {
                        self.SkillSet.is_active: 1,
                        self.SkillSet.gmt_modified: func.now(),
                    },
                    synchronize_session=False,
                )
            )

    def delete_by_bot_id(self, bot_id: str, owner_id: str) -> int:
        env = get_current_env()
        with self._db.orm_session() as db:
            ids = [
                r[0]
                for r in db.query(self.SkillSet.id)
                .filter(
                    self.SkillSet.bolt_id == bot_id,
                    self.SkillSet.user_id == _normalize_user_id(owner_id),
                    self.SkillSet.env == env,
                )
                .all()
            ]
            count = len(ids)
            if count == 0:
                return 0
            db.query(self.SkillSetSkill).filter(
                self.SkillSetSkill.skill_set_id.in_(ids)
            ).delete(synchronize_session=False)
            # Prod tolerates a missing ac_skill_set_mcp table (added
            # after the original schema; legacy DBs may lack it) — it
            # wraps this DELETE in a plain try/except swallowing
            # "doesn't exist". Faithful reproduction = the SAME plain
            # try/except, NOT a SAVEPOINT: prod's ZdasDB.orm_session()
            # runs at isolation_level=AUTOCOMMIT, so a failed
            # statement is its own auto-committed unit and does not
            # taint the subsequent skill_set DELETE (exactly as prod's
            # raw cursor.execute did). A begin_nested() SAVEPOINT
            # would itself break under AUTOCOMMIT on MySQL/OceanBase
            # (no outer txn → the ROLLBACK TO SAVEPOINT errors with
            # "SAVEPOINT ... does not exist"). On SQLite (test/local)
            # the table is always present so this branch is inert.
            try:
                db.query(self.SkillSetMCPServer).filter(
                    self.SkillSetMCPServer.skill_set_id.in_(ids)
                ).delete(synchronize_session=False)
            except Exception as e:  # noqa: BLE001 - prod parity
                msg = str(e)
                if (
                    "doesn't exist" not in msg
                    and "no such table" not in msg
                ):
                    raise
            db.query(self.SkillSet).filter(
                self.SkillSet.bolt_id == bot_id,
                self.SkillSet.user_id == _normalize_user_id(owner_id),
                self.SkillSet.env == env,
            ).delete(synchronize_session=False)
            return count

    def set_skillset_active(
        self, env: str, skillset_id: str, is_active: int
    ) -> int:
        with self._db.orm_session() as db:
            return (
                db.query(self.SkillSet)
                .filter(
                    self.SkillSet.id == int(skillset_id),
                    self.SkillSet.env == env,
                )
                .update(
                    {
                        self.SkillSet.is_active: is_active,
                        self.SkillSet.gmt_modified: func.now(),
                    },
                    synchronize_session=False,
                )
            )
