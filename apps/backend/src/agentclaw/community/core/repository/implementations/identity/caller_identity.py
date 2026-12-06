"""Transactional persistence for service-Bot Caller configuration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from injector import inject

from agentclaw.community.core.bot_collaborator.models import BotCollabLockModel
from agentclaw.community.core.caller_identity.contracts import (
    CallerCliNotFoundError,
    CliCallTypeMutationResult,
    CallerIdentityIrreversibleError,
    DraftCallTypeCompensationResult,
    DraftCallTypeMutationResult,
)
from agentclaw.community.core.caller_identity.models import (
    BotCliCallConfigModel,
    BotMcpCallConfigModel,
    McpCallType,
)
from agentclaw.community.core.caller_identity.contracts import CallerIdentityEngineChangedError, CallerIdentityLockMismatchError
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.repository.protocols.identity import CallerIdentityRepositoryProtocol
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import _begin_sqlite_write


logger = get_logger()


class CallerIdentityRepository(
    CallerIdentityRepositoryProtocol,
):
    """Keep MCP overrides and the Bot aggregate in one database transaction."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    @staticmethod
    def _verify_lock(
        session,
        *,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        env: str,
    ) -> None:
        """Re-check the caller's collaboration lock inside the write transaction."""
        if lock_epoch is not None:
            # 以下为安全注释COSEC：在写事务内锁定并校验 lock，拒绝过期/被夺取的授权。
            lock = (
                session.query(BotCollabLockModel)
                .filter(
                    BotCollabLockModel.lock_key == lock_key,
                    BotCollabLockModel.holder_user_id == lock_holder_user_id,
                    BotCollabLockModel.id == lock_epoch,
                    BotCollabLockModel.env == env,
                )
                .with_for_update()
                .one_or_none()
            )
            if lock is None:
                raise CallerIdentityLockMismatchError
            return
        lock = (
            session.query(BotCollabLockModel)
            .filter(
                BotCollabLockModel.lock_key == lock_key,
                BotCollabLockModel.env == env,
            )
            .with_for_update()
            .one_or_none()
        )
        if lock is not None:
            raise CallerIdentityLockMismatchError

    def replace_draft_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        server_code: str,
        call_type: McpCallType,
        modifier_id: str,
        effective_server_codes: set[str],
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        allow_owner_transition: bool = False,
    ) -> DraftCallTypeMutationResult:
        normalized_call_type = McpCallType.parse(call_type)
        env = get_current_env()
        with self._db.transactional_orm_session() as session:
            _begin_sqlite_write(session)
            if lock_epoch is not None:
                # COSEC: verify the exact lock inside the write transaction so a
                # released or stolen lock cannot authorize a stale mutation.
                lock = (
                    session.query(BotCollabLockModel)
                    .filter(
                        BotCollabLockModel.lock_key == lock_key,
                        BotCollabLockModel.holder_user_id == lock_holder_user_id,
                        BotCollabLockModel.id == lock_epoch,
                        BotCollabLockModel.env == env,
                    )
                    .with_for_update()
                    .one_or_none()
                )
                if lock is None:
                    raise CallerIdentityLockMismatchError
            else:
                # COSEC: repeat the unlocked-path check in the write
                # transaction. A lock created after the service check must not
                # be bypassed by an omitted epoch.
                lock = (
                    session.query(BotCollabLockModel)
                    .filter(
                        BotCollabLockModel.lock_key == lock_key,
                        BotCollabLockModel.env == env,
                    )
                    .with_for_update()
                    .one_or_none()
                )
                if lock is not None:
                    raise CallerIdentityLockMismatchError
            bot = (
                session.query(BotModel)
                .filter(BotModel.id == bot_pk, BotModel.env == env)
                .with_for_update()
                .one()
            )
            if bot.active_engine != engine_type:
                raise CallerIdentityEngineChangedError
            if collect_effective_cli_codes is not None:
                effective_cli_codes = collect_effective_cli_codes(bot.to_dict())
            row = (
                session.query(BotMcpCallConfigModel)
                .filter(
                    BotMcpCallConfigModel.bot_pk == bot_pk,
                    BotMcpCallConfigModel.server_code == server_code,
                    BotMcpCallConfigModel.engine_type == engine_type,
                    BotMcpCallConfigModel.env == env,
                )
                .one_or_none()
            )
            previous = McpCallType.parse(row.call_type) if row is not None else None
            if normalized_call_type is McpCallType.OWNER:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(
                    BotMcpCallConfigModel(
                        bot_pk=bot_pk,
                        server_code=server_code,
                        engine_type=engine_type,
                        call_type=normalized_call_type.value,
                        modifier_id=modifier_id,
                        env=env,
                    )
                )
            else:
                row.call_type = normalized_call_type.value
                row.modifier_id = modifier_id

            session.flush()
            aggregate = self._aggregate(
                session,
                bot_pk=bot_pk,
                engine_type=engine_type,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                env=env,
            )
            # COSEC: the aggregate transition is checked while holding the Bot
            # row lock; only the service-authorized admin exception may downgrade.
            removes_last_caller = (
                previous is McpCallType.CALLER
                and normalized_call_type is McpCallType.OWNER
                and aggregate is McpCallType.OWNER
            )
            if removes_last_caller and not allow_owner_transition:
                logger.warning(
                    "caller_mcp_call_type_update_rejected_irreversible "
                    "bot_pk=%s server_code=%s previous_bot_call_type=%s "
                    "next_bot_call_type=%s",
                    bot_pk,
                    server_code,
                    McpCallType.CALLER.value,
                    aggregate.value,
                )
                raise CallerIdentityIrreversibleError
            if removes_last_caller:
                logger.info(
                    "caller_owner_transition_authorized bot_pk=%s resource_type=mcp "
                    "resource_code=%s actor_id=%s engine_type=%s env=%s",
                    bot_pk, server_code, modifier_id, engine_type, env,
                )
            revision = int(bot.caller_config_revision or 0) + 1
            bot.call_type = aggregate.value
            bot.caller_config_revision = revision
            bot.modifier_id = modifier_id

        logger.info(
            "caller_mcp_call_type_updated bot_pk=%s server_code=%s call_type=%s "
            "bot_call_type=%s revision=%s",
            bot_pk,
            server_code,
            normalized_call_type.value,
            aggregate.value,
            revision,
        )
        return DraftCallTypeMutationResult(
            previous_explicit_call_type=previous,
            bot_call_type=aggregate,
            revision=revision,
        )

    def replace_draft_cli_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        cli_code: str,
        call_type: McpCallType,
        modifier_id: str,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        effective_server_codes: set[str] | None = None,
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
        allow_owner_transition: bool = False,
    ) -> CliCallTypeMutationResult:
        """Save one CLI override and atomically refresh the Bot aggregate."""
        normalized_call_type = McpCallType.parse(call_type)
        env = get_current_env()
        with self._db.transactional_orm_session() as session:
            _begin_sqlite_write(session)
            self._verify_lock(
                session,
                lock_key=lock_key,
                lock_holder_user_id=lock_holder_user_id,
                lock_epoch=lock_epoch,
                env=env,
            )
            bot = (
                session.query(BotModel)
                .filter(BotModel.id == bot_pk, BotModel.env == env)
                .with_for_update()
                .one()
            )
            if bot.active_engine != engine_type:
                raise CallerIdentityEngineChangedError
            if collect_effective_cli_codes is not None:
                effective_cli_codes = collect_effective_cli_codes(bot.to_dict())
            if effective_cli_codes is not None and cli_code not in effective_cli_codes:
                raise CallerCliNotFoundError
            row = (
                session.query(BotCliCallConfigModel)
                .filter(
                    BotCliCallConfigModel.bot_pk == bot_pk,
                    BotCliCallConfigModel.cli_code == cli_code,
                    BotCliCallConfigModel.engine_type == engine_type,
                    BotCliCallConfigModel.env == env,
                )
                .with_for_update()
                .one_or_none()
            )
            previous = McpCallType.parse(row.call_type) if row is not None else None
            if normalized_call_type is McpCallType.OWNER:
                revision = int(row.revision) + 1 if row is not None else 0
                if row is not None:
                    session.delete(row)
            elif row is None:
                revision = 1
                session.add(BotCliCallConfigModel(
                    bot_pk=bot_pk,
                    cli_code=cli_code,
                    engine_type=engine_type,
                    call_type=McpCallType.CALLER.value,
                    modifier_id=modifier_id,
                    revision=revision,
                    env=env,
                ))
            else:
                revision = int(row.revision) + 1
                row.call_type = McpCallType.CALLER.value
                row.modifier_id = modifier_id
                row.revision = revision
            session.flush()
            aggregate = self._aggregate(
                session,
                bot_pk=bot_pk,
                engine_type=engine_type,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                env=env,
            )
            # COSEC: keep the established caller-to-owner guard while holding
            # the Bot row lock; only a trusted admin exception may downgrade.
            removes_last_caller = (
                previous is McpCallType.CALLER
                and normalized_call_type is McpCallType.OWNER
                and aggregate is McpCallType.OWNER
            )
            if removes_last_caller and not allow_owner_transition:
                logger.warning(
                    "caller_cli_call_type_update_rejected_irreversible "
                    "bot_pk=%s cli_code=%s previous_bot_call_type=%s "
                    "next_bot_call_type=%s",
                    bot_pk,
                    cli_code,
                    McpCallType.CALLER.value,
                    aggregate.value,
                )
                raise CallerIdentityIrreversibleError
            if removes_last_caller:
                logger.info(
                    "caller_owner_transition_authorized bot_pk=%s resource_type=cli "
                    "resource_code=%s actor_id=%s engine_type=%s env=%s",
                    bot_pk, cli_code, modifier_id, engine_type, env,
                )
            caller_config_revision = int(bot.caller_config_revision or 0) + 1
            bot.call_type = aggregate.value
            bot.caller_config_revision = caller_config_revision
            bot.modifier_id = modifier_id
        logger.info(
            "caller_cli_call_type_saved bot_pk=%s cli_code=%s call_type=%s "
            "bot_call_type=%s revision=%s caller_config_revision=%s",
            bot_pk,
            cli_code,
            normalized_call_type.value,
            aggregate.value,
            revision,
            caller_config_revision,
        )
        return CliCallTypeMutationResult(
            previous_explicit_call_type=previous,
            revision=revision,
            bot_call_type=aggregate,
            caller_config_revision=caller_config_revision,
        )

    def compensate_draft_cli_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        cli_code: str,
        previous_explicit_call_type: McpCallType | None,
        modifier_id: str,
        expected_revision: int,
        expected_caller_config_revision: int,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        effective_server_codes: set[str] | None = None,
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
    ) -> bool:
        env = get_current_env()
        with self._db.transactional_orm_session() as session:
            _begin_sqlite_write(session)
            self._verify_lock(
                session,
                lock_key=lock_key,
                lock_holder_user_id=lock_holder_user_id,
                lock_epoch=lock_epoch,
                env=env,
            )
            bot = (
                session.query(BotModel)
                .filter(BotModel.id == bot_pk, BotModel.env == env)
                .with_for_update()
                .one()
            )
            if bot.active_engine != engine_type:
                raise CallerIdentityEngineChangedError
            if int(bot.caller_config_revision or 0) != expected_caller_config_revision:
                return False
            row = (
                session.query(BotCliCallConfigModel)
                .filter(
                    BotCliCallConfigModel.bot_pk == bot_pk,
                    BotCliCallConfigModel.cli_code == cli_code,
                    BotCliCallConfigModel.engine_type == engine_type,
                    BotCliCallConfigModel.env == env,
                )
                .with_for_update()
                .one_or_none()
            )
            if previous_explicit_call_type is None:
                if row is None:
                    if expected_revision != 0:
                        return False
                elif int(row.revision) == expected_revision:
                    session.delete(row)
                else:
                    return False
            elif row is None:
                session.add(BotCliCallConfigModel(
                    bot_pk=bot_pk,
                    cli_code=cli_code,
                    engine_type=engine_type,
                    call_type=previous_explicit_call_type.value,
                    modifier_id=modifier_id,
                    revision=expected_revision + 1,
                    env=env,
                ))
            elif int(row.revision) == expected_revision:
                row.call_type = previous_explicit_call_type.value
                row.modifier_id = modifier_id
                row.revision = expected_revision + 1
            else:
                return False
            session.flush()
            if collect_effective_cli_codes is not None:
                effective_cli_codes = collect_effective_cli_codes(bot.to_dict())
            aggregate = self._aggregate(
                session,
                bot_pk=bot_pk,
                engine_type=engine_type,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                env=env,
            )
            caller_config_revision = expected_caller_config_revision + 1
            bot.call_type = aggregate.value
            bot.caller_config_revision = caller_config_revision
            bot.modifier_id = modifier_id
        logger.warning(
            "caller_cli_call_type_compensated bot_pk=%s cli_code=%s "
            "bot_call_type=%s caller_config_revision=%s",
            bot_pk,
            cli_code,
            aggregate.value,
            caller_config_revision,
        )
        return True

    def list_default_cli_exclusions(self, *, bot: dict) -> set[str]:
        from agentclaw.community.core.mcp.services.cli_defaults import cli_set_scope
        from agentclaw.community.core.repository.implementations.skill_center.cli_control_plane import (
            read_default_cli_exclusions,
        )

        with self._db.orm_session() as session:
            return read_default_cli_exclusions(session, cli_set_scope(bot))

    def recompute_draft_call_type(
        self,
        *,
        bot_pk: int,
        collect_effective_codes: Callable[[Mapping[str, Any]], tuple[set[str], set[str]]],
    ) -> tuple[McpCallType, int, str] | None:
        """Refresh the aggregate under the Bot fence, preserving sparse rows."""
        env = get_current_env()
        with self._db.transactional_orm_session() as session:
            _begin_sqlite_write(session)
            bot = (
                session.query(BotModel)
                .filter_by(id=bot_pk, env=env, is_delete=0, bot_type="service")
                .with_for_update()
                .one_or_none()
            )
            if bot is None:
                return None
            server_codes, cli_codes = collect_effective_codes(bot.to_dict())
            aggregate = self._aggregate(
                session, bot_pk=bot_pk, engine_type=bot.active_engine,
                effective_server_codes=server_codes, effective_cli_codes=cli_codes, env=env,
            )
            if aggregate.value == bot.call_type:
                return None
            revision = int(bot.caller_config_revision or 0) + 1
            bot.call_type = aggregate.value
            bot.caller_config_revision = revision
            return aggregate, revision, str(bot.owner_id)

    def list_draft_cli_call_types(
        self,
        bot_pk: int,
        engine_type: str,
    ) -> dict[str, McpCallType]:
        env = get_current_env()
        with self._db.orm_session() as session:
            rows = (
                session.query(BotCliCallConfigModel)
                .filter(
                    BotCliCallConfigModel.bot_pk == bot_pk,
                    BotCliCallConfigModel.engine_type == engine_type,
                    BotCliCallConfigModel.env == env,
                )
                .order_by(BotCliCallConfigModel.cli_code.asc())
                .all()
            )
            return {row.cli_code: McpCallType.parse(row.call_type) for row in rows}

    def compensate_draft_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        server_code: str,
        previous_explicit_call_type: McpCallType | None,
        modifier_id: str,
        effective_server_codes: set[str],
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
        expected_revision: int,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
    ) -> DraftCallTypeCompensationResult:
        env = get_current_env()
        with self._db.transactional_orm_session() as session:
            _begin_sqlite_write(session)
            if lock_epoch is not None:
                lock = (
                    session.query(BotCollabLockModel)
                    .filter(
                        BotCollabLockModel.lock_key == lock_key,
                        BotCollabLockModel.holder_user_id == lock_holder_user_id,
                        BotCollabLockModel.id == lock_epoch,
                        BotCollabLockModel.env == env,
                    )
                    .with_for_update()
                    .one_or_none()
                )
                if lock is None:
                    raise CallerIdentityLockMismatchError
            else:
                # COSEC: do not roll back an unlocked mutation after another
                # editor has established a collaboration lock.
                lock = (
                    session.query(BotCollabLockModel)
                    .filter(
                        BotCollabLockModel.lock_key == lock_key,
                        BotCollabLockModel.env == env,
                    )
                    .with_for_update()
                    .one_or_none()
                )
                if lock is not None:
                    raise CallerIdentityLockMismatchError
            bot = (
                session.query(BotModel)
                .filter(BotModel.id == bot_pk, BotModel.env == env)
                .with_for_update()
                .one()
            )
            if bot.active_engine != engine_type:
                raise CallerIdentityEngineChangedError
            if int(bot.caller_config_revision or 0) != expected_revision:
                return DraftCallTypeCompensationResult(
                    applied=False,
                    bot_call_type=McpCallType.parse(bot.call_type),
                    revision=int(bot.caller_config_revision or 0),
                )
            row = (
                session.query(BotMcpCallConfigModel)
                .filter(
                    BotMcpCallConfigModel.bot_pk == bot_pk,
                    BotMcpCallConfigModel.server_code == server_code,
                    BotMcpCallConfigModel.engine_type == engine_type,
                    BotMcpCallConfigModel.env == env,
                )
                .one_or_none()
            )
            if previous_explicit_call_type is None:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(
                    BotMcpCallConfigModel(
                        bot_pk=bot_pk,
                        server_code=server_code,
                        engine_type=engine_type,
                        call_type=previous_explicit_call_type.value,
                        modifier_id=modifier_id,
                        env=env,
                    )
                )
            else:
                row.call_type = previous_explicit_call_type.value
                row.modifier_id = modifier_id
            session.flush()
            if collect_effective_cli_codes is not None:
                effective_cli_codes = collect_effective_cli_codes(bot.to_dict())
            aggregate = self._aggregate(
                session,
                bot_pk=bot_pk,
                engine_type=engine_type,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                env=env,
            )
            revision = expected_revision + 1
            bot.call_type = aggregate.value
            bot.caller_config_revision = revision
            bot.modifier_id = modifier_id
        logger.warning(
            "caller_mcp_call_type_compensated bot_pk=%s server_code=%s revision=%s",
            bot_pk,
            server_code,
            revision,
        )
        return DraftCallTypeCompensationResult(
            applied=True,
            bot_call_type=aggregate,
            revision=revision,
        )

    def list_draft_call_types(
        self,
        bot_pk: int,
        engine_type: str,
    ) -> dict[str, McpCallType]:
        env = get_current_env()
        with self._db.orm_session() as session:
            rows = (
                session.query(BotMcpCallConfigModel)
                .filter(
                    BotMcpCallConfigModel.bot_pk == bot_pk,
                    BotMcpCallConfigModel.engine_type == engine_type,
                    BotMcpCallConfigModel.env == env,
                )
                .order_by(BotMcpCallConfigModel.server_code.asc())
                .all()
            )
            return {row.server_code: McpCallType.parse(row.call_type) for row in rows}

    @staticmethod
    def _aggregate(
        session,
        *,
        bot_pk: int,
        engine_type: str,
        effective_server_codes: set[str] | None,
        effective_cli_codes: set[str] | None = None,
        env: str,
    ) -> McpCallType:
        mcp_query = session.query(BotMcpCallConfigModel.call_type).filter(
            BotMcpCallConfigModel.bot_pk == bot_pk,
            BotMcpCallConfigModel.engine_type == engine_type,
            BotMcpCallConfigModel.env == env,
        )
        if effective_server_codes is not None:
            if not effective_server_codes:
                mcp_rows = []
            else:
                mcp_rows = mcp_query.filter(
                    BotMcpCallConfigModel.server_code.in_(effective_server_codes)
                ).all()
        else:
            mcp_rows = mcp_query.all()
        cli_query = session.query(BotCliCallConfigModel.call_type).filter(
            BotCliCallConfigModel.bot_pk == bot_pk,
            BotCliCallConfigModel.engine_type == engine_type,
            BotCliCallConfigModel.env == env,
        )
        if effective_cli_codes is not None:
            if not effective_cli_codes:
                cli_rows = []
            else:
                cli_rows = cli_query.filter(
                    BotCliCallConfigModel.cli_code.in_(effective_cli_codes)
                ).all()
        else:
            cli_rows = cli_query.all()
        return (
            McpCallType.CALLER
            if any(
                McpCallType.parse(row.call_type) is McpCallType.CALLER
                for row in [*mcp_rows, *cli_rows]
            )
            else McpCallType.OWNER
        )
