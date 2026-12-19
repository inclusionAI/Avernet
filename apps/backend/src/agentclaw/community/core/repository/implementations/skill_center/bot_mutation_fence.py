"""Serialize one persisted Bot's capability mutations in their DB transaction."""

from contextlib import contextmanager

from sqlalchemy.orm import Query, Session

from agentclaw.community.core.repository.implementations.config.common_config import CommonConfigRepository
from agentclaw.community.core.repository.implementations.skill_center.default_skill_allowlist_ops import (
    reserve_default_allowlist_config,
)
from agentclaw.community.core.skill_center.default_skill_allowlist import (
    BUSINESS_CODE,
    PARAM_CODE,
    DefaultSkillAllowlistConfigError,
    DefaultSkillEligibility,
    UNRESTRICTED,
)
from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.devices.services.device_context import (
    RuntimeBindingChangedError,
    expected_runtime_binding,
)

from agentclaw.community.core.skill_center.errors import (
    SkillSetControlPlaneLockUnavailableError,
)
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


def _capability_bots(
    session: Session, *, bot_id: str, entity_id: str, env: str | None,
) -> Query[BotModel]:
    return session.query(BotModel).filter(
        BotModel.avernet_tenant == get_current_avernet_tenant(),
        BotModel.env == (env or get_current_env()),
        BotModel.bot_id == bot_id,
        BotModel.entity_id == entity_id,
        BotModel.is_delete == 0,
    )


def _begin_sqlite_write(session: Session) -> None:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite has no FOR UPDATE. Acquire the write lock before making a
        # projection or capability decision from the current committed state.
        connection = session.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def find_capability_bot(
    session: Session, *, bot_id: str, entity_id: str, env: str | None = None, lock: bool = False,
) -> BotModel | None:
    query = _capability_bots(session, bot_id=bot_id, entity_id=entity_id, env=env)
    if lock:
        _begin_sqlite_write(session)
        query = query.with_for_update()
    rows = query.limit(2).all()
    if len(rows) > 1:
        raise SkillSetControlPlaneLockUnavailableError("Bot capability fence unavailable")
    return rows[0] if rows else None


def require_locked_capability_bot(
    session: Session, *, bot_id: str, entity_id: str,
) -> BotModel:
    bot = find_capability_bot(session, bot_id=bot_id, entity_id=entity_id, lock=True)
    if bot is None:
        raise SkillSetControlPlaneLockUnavailableError("Bot capability fence unavailable")
    return bot


def verify_runtime_binding_for_write(
    session: Session, *, bot_id: str, entity_id: str, locked_bot: BotModel | None = None,
) -> None:
    expected = expected_runtime_binding(bot_id, entity_id)
    if expected is None:
        return
    bot = locked_bot or require_locked_capability_bot(session, bot_id=bot_id, entity_id=entity_id)
    if bot.binding_id != expected.binding_id or bot.owner_id != expected.owner_id:
        raise RuntimeBindingChangedError("Bot Runtime binding changed before capability commit")
    binding = session.query(EntityDeviceBinding).filter_by(
        id=bot.binding_id, env=bot.env,
    ).with_for_update().one_or_none()
    if binding is None or binding.device_id != expected.device_id:
        raise RuntimeBindingChangedError("Bot Runtime device changed before capability commit")


def lock_bot_capabilities(
    session: Session, *, bot_id: str, entity_id: str, env: str | None = None,
) -> None:
    rows = (
        _capability_bots(session, bot_id=bot_id, entity_id=entity_id, env=env)
        .with_entities(BotModel.id)
        .with_for_update()
        .all()
    )
    if len(rows) != 1:
        raise SkillSetControlPlaneLockUnavailableError("Bot capability fence unavailable")


class SkillBatchTransactions:
    def default_skill_eligibility(
        self,
        *,
        bot_id: str,
        owner_id: str,
        staff_id: str | None = None,
        session: Session | None = None,
    ) -> DefaultSkillEligibility:
        if self._allowlist is None:
            return UNRESTRICTED
        batch = self._batch_skill_eligibility.get()
        key = (bot_id, owner_id)
        if batch is not None and key in batch:
            return batch[key]
        batch_session = self._batch_session.get()
        if batch_session is not None:
            return self._locked_default_skill_eligibility(
                batch_session, bot_id=bot_id, owner_id=owner_id, env=get_current_env(),
            )
        if session is None:
            snapshot = self._allowlist.load()
            if snapshot.rules and staff_id is None:
                with self._db.orm_session() as read_session:
                    bot = find_capability_bot(
                        read_session, bot_id=bot_id, entity_id=owner_id
                    )
                    staff_id = bot.owner_id if bot is not None else ""
        else:
            # The local SQLite pool can share one connection with this write UoW.
            # Reading through a separate repository Session could commit it early.
            try:
                row = CommonConfigRepository.read_in_session(
                    session,
                    business_code=BUSINESS_CODE,
                    param_code=PARAM_CODE,
                    env=get_current_env(),
                )
            except Exception as exc:
                raise DefaultSkillAllowlistConfigError(
                    "Cannot read Default Skill allowlist configuration"
                ) from exc
            snapshot = self._allowlist.snapshot_from_record(row)
            if snapshot.rules and staff_id is None:
                bot = find_capability_bot(session, bot_id=bot_id, entity_id=owner_id)
                staff_id = bot.owner_id if bot is not None else ""
        eligibility = DefaultSkillEligibility(snapshot, staff_id or "")
        if batch is not None:
            batch[key] = eligibility
        return eligibility

    def _locked_default_skill_eligibility(
        self, session: Session, *, bot_id: str, owner_id: str, env: str,
    ) -> DefaultSkillEligibility:
        """Read the policy and the persisted owner while holding both write fences."""
        if self._allowlist is None:
            return UNRESTRICTED
        batch = self._batch_skill_eligibility.get()
        key = (bot_id, owner_id)
        if batch is not None and key in batch:
            return batch[key]
        bot = find_capability_bot(
            session, bot_id=bot_id, entity_id=owner_id, env=env, lock=True
        )
        if bot is None:
            raise SkillSetControlPlaneLockUnavailableError("Bot capability fence unavailable")

        try:
            row = CommonConfigRepository.read_in_session(
                session, business_code=BUSINESS_CODE, param_code=PARAM_CODE, env=env,
                locked=True,
            )
            if row is None and session.get_bind().dialect.name != "sqlite":
                # A missing row has no portable row lock at READ COMMITTED.
                reserve_default_allowlist_config(session, env=env)
                row = CommonConfigRepository.read_in_session(
                    session, business_code=BUSINESS_CODE, param_code=PARAM_CODE,
                    env=env, locked=True,
                )
                if row is None:
                    raise RuntimeError("Default Skill allowlist config reservation failed")
        except Exception as exc:
            raise DefaultSkillAllowlistConfigError(
                "Cannot lock Default Skill allowlist configuration"
            ) from exc
        eligibility = DefaultSkillEligibility(
            self._allowlist.snapshot_from_record(row), bot.owner_id or ""
        )
        if batch is not None:
            batch[key] = eligibility
        return eligibility

    @contextmanager
    def skill_batch(self, *, bot_id: str, owner_id: str):
        """Commit a batch together while serializing other Bot capability writes."""
        policy_token = self._batch_skill_eligibility.set({})
        try:
            if self._batch_session.get() is not None:
                # The enclosing projection mutation already owns the same Bot lock.
                yield
                return
            with self._db.transactional_orm_session() as session:
                _begin_sqlite_write(session)
                lock_bot_capabilities(session, bot_id=bot_id, entity_id=owner_id)
                token = self._batch_session.set(session)
                try:
                    yield
                finally:
                    self._batch_session.reset(token)
        finally:
            self._batch_skill_eligibility.reset(policy_token)

    @contextmanager
    def _skill_mutation_session(self):
        session = self._batch_session.get()
        if session is None:
            with self._db.transactional_orm_session() as session:
                yield session
        else:
            with session.begin_nested():
                yield session
