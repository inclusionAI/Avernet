"""Owner-managed MCP identity configuration and Bot-level Caller decisions."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import time
from typing import Any

from agentclaw.community.core.access import admin_scopes
from agentclaw.community.core.errors import InheritedPassportScopeError
from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.repository.protocols.bot import CollaboratorRepositoryProtocol
from agentclaw.community.core.repository.protocols.bot import BotCollabLockRepositoryProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import (
    CollaboratorServiceProtocol,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_collaborator.protocols import (
    resolve_operable_permission_level,
)
from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.caller_identity.contracts import (
    CALLER_IDENTITY_CAPABILITY,
    CallerBcsSyncError,
    CallerCallTypeInvalidError,
    CallerCliNotFoundError,
    CallerCliSyncError,
    CallerContext,
    CallerIamTokenContext,
    CallerIdentityAmbiguousError,
    CallerIdentityPermissionError,
    CallerIdentityReadOnlyError,
    CallerIdentityStage,
    CallerLockEpochError,
    CallerMcpNotFoundError,
    CallerMcpSyncError,
    McpCallType,
    CliCallTypeUpdateResult,
    McpCallTypeUpdateResult,
)
from agentclaw.community.core.caller_identity.credential import (
    CALLER_CHAT_TASK,
    AuthContext,
    CallerToken,
)
from agentclaw.community.core.caller_identity.guard import (
    load_bot,
)
from agentclaw.community.core.caller_identity.session_validator import CallerSessionValidator
from agentclaw.community.core.caller_identity.protocols import (
    BcsCallerConfigSyncProtocol,
    CallerMcpSyncProtocol,
    CallerRuntimeUpdaterProtocol,
    CallerTokenProviderProtocol,
)
from agentclaw.community.core.repository.protocols.identity import CallerIdentityRepositoryProtocol
from agentclaw.community.core.caller_identity.contracts import CallerIdentityEngineChangedError, CallerIdentityLockMismatchError
from agentclaw.community.core.mcp.services.repositories import BotMCPProvider
from agentclaw.community.core.mcp.services.cli_passport_scope import (
    CliPassportScopeReconciler,
    inherited_identity_source,
)
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.caller_identity.caller_identity_service_protocol import CallerIdentityServiceProtocol
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.core.skill_center.services.skill_set_clis import BotCliCollector


logger = get_logger()


class CallerIdentityService(CallerIdentityServiceProtocol):
    """Persist per-resource modes and expose the aggregate Bot call type."""

    def __init__(
        self,
        *,
        bot_repository: BotRepository,
        collaborator_repository: CollaboratorRepositoryProtocol,
        lock_repository: BotCollabLockRepositoryProtocol,
        mcp_provider: BotMCPProvider,
        cli_collector: BotCliCollector,
        repository: CallerIdentityRepositoryProtocol,
        mcp_sync_service: CallerMcpSyncProtocol,
        passport_plugin: PassportPlugin | None = None,
        cli_scope_reconciler: CliPassportScopeReconciler | None = None,
        collaborator_service: CollaboratorServiceProtocol | None = None,
        session_validator: CallerSessionValidator,
        bcs_caller_sync: BcsCallerConfigSyncProtocol,
    ) -> None:
        self._session_validator = session_validator
        self._bcs_caller_sync = bcs_caller_sync
        self._bot_repository = bot_repository
        self._collaborator_repository = collaborator_repository
        self._collaborator_service = collaborator_service
        self._lock_repository = lock_repository
        self._mcp_provider = mcp_provider
        self._cli_collector = cli_collector
        self._repository = repository
        self._mcp_sync_service = mcp_sync_service
        self._cli_scope_reconciler = cli_scope_reconciler or (
            CliPassportScopeReconciler(
                passport_plugin=passport_plugin,
                bot_repository=bot_repository,
                identity_repository=repository,
            )
            if passport_plugin is not None
            else None
        )

    @staticmethod
    def _authorize_call_type_edit(
        bot: Mapping[str, Any] | None,
        *,
        bot_id: str,
        actor_id: str,
        call_type: McpCallType,
        resource_type: str,
        resource_code: str,
    ) -> bool:
        """Authorize only call-type mutations, without widening shared asset guards."""
        owner_id = str(bot.get("owner_id") or "") if bot is not None else ""
        entity_id = str(bot["entity_id"]) if bot is not None else ""
        # COSEC: only trusted configuration grants cross-owner edit authority.
        # Owner Caller requests need no elevated role; Owner intent does.
        is_super_admin = (
            bot is not None
            and (actor_id != owner_id or call_type is McpCallType.OWNER)
            and actor_id in admin_scopes.super_admin()
        )
        context = (bot_id, actor_id, owner_id, entity_id, resource_type, resource_code)
        fields = "bot_id=%s actor_id=%s owner_id=%s entity_id=%s resource_type=%s resource_code=%s"
        if bot is None or (actor_id != owner_id and not is_super_admin):
            logger.warning(
                "caller_call_type_edit_denied " + fields + " reason=%s",
                *context, "bot_not_found" if bot is None else "not_owner_or_super_admin",
            )
            raise CallerIdentityPermissionError
        if bot.get("bot_type") != "service" or bot.get("status") != "ACTIVE":
            logger.warning(
                "caller_call_type_edit_denied " + fields + " reason=inactive_or_non_service",
                *context,
            )
            raise CallerIdentityReadOnlyError
        source_id = inherited_identity_source(bot)
        if source_id is not None:
            raise InheritedPassportScopeError(
                f"Manage Caller identity for {resource_type.upper()} {resource_code!r} "
                f"on identity source Bot {source_id!r}."
            )
        logger.info(
            "caller_call_type_edit_authorized " + fields + " reason=%s",
            *context, "owner" if actor_id == owner_id else "super_admin",
        )
        return is_super_admin

    async def update_mcp_call_type(
        self,
        *,
        bot_id: str,
        server_code: str,
        call_type: McpCallType,
        actor_id: str,
        lock_epoch: int | None = None,
        entity_id: str | None = None,
    ) -> McpCallTypeUpdateResult:
        """Update draft state, then synchronously refresh Agent Principal."""
        normalized_call_type = self._parse_call_type(call_type)
        if entity_id is not None:
            bot = self._bot_repository.get_by_id_and_entity(bot_id, entity_id)
        else:
            try:
                # COSEC: do not select an arbitrary duplicate Bot when callers
                # omit entity_id; the mutation must fail closed.
                bot = self._bot_repository.get_unique_by_id(bot_id)
            except BotLookupAmbiguousError as exc:
                logger.warning(
                    "caller_mcp_call_type_update_rejected_ambiguous_bot bot_id=%s",
                    bot_id,
                )
                raise CallerIdentityAmbiguousError from exc
        is_super_admin = self._authorize_call_type_edit(
            bot, bot_id=bot_id, actor_id=actor_id, call_type=normalized_call_type,
            resource_type="mcp", resource_code=server_code,
        )
        owner_id = str(bot["owner_id"])
        engine_type = str(bot["active_engine"])
        effective_mcps = self._effective_mcps(bot)
        effective_cli_codes = self._cli_collector.collect_bot_active_clis(bot)
        if server_code not in effective_mcps:
            raise CallerMcpNotFoundError

        lock_key = f"{bot_id}:{stable_resource_owner_id(bot)}"
        lock = self._lock_repository.get_by_key(lock_key)
        if lock_epoch is None:
            if lock is not None:
                logger.warning(
                    "caller_mcp_call_type_update_rejected_missing_lock_epoch "
                    "bot_id=%s",
                    bot_id,
                )
                raise CallerLockEpochError
        elif lock is None or lock.holder_user_id != actor_id or lock.id != lock_epoch:
            raise CallerLockEpochError

        try:
            mutation = self._repository.replace_draft_call_type(
                bot_pk=int(bot["id"]),
                engine_type=engine_type,
                server_code=server_code,
                call_type=normalized_call_type,
                modifier_id=actor_id,
                effective_server_codes=set(effective_mcps),
                effective_cli_codes=effective_cli_codes,
                collect_effective_cli_codes=self._cli_collector.collect_bot_active_clis,
                lock_key=lock_key,
                lock_holder_user_id=actor_id,
                lock_epoch=lock_epoch,
                # COSEC: membership was verified from server-side config.
                allow_owner_transition=(
                    normalized_call_type is McpCallType.OWNER
                    and is_super_admin
                ),
            )
        except CallerIdentityLockMismatchError as exc:
            raise CallerLockEpochError from exc
        except CallerIdentityEngineChangedError as exc:
            raise CallerIdentityReadOnlyError from exc

        try:
            identity_modes = self._repository.list_draft_call_types(
                int(bot["id"]),
                engine_type,
            )
            result = await self._mcp_sync_service.sync_mcp_identity_to_agent_principal(
                user_id=owner_id,
                entity_id=str(bot["entity_id"]),
                bot_id=bot_id,
                entity_type=str(bot.get("entity_type") or "staff"),
                engine_type=engine_type,
                active_mcps=list(effective_mcps.values()),
                identity_modes=identity_modes,
            )
        except Exception:
            result = {"success": False}
        if not isinstance(result, Mapping) or result.get("success") is not True:
            self._compensate_after_sync_failure(
                bot=bot,
                bot_id=bot_id,
                server_code=server_code,
                engine_type=engine_type,
                mutation=mutation,
                effective_server_codes=set(effective_mcps),
                effective_cli_codes=effective_cli_codes,
                actor_id=actor_id,
                lock_epoch=lock_epoch,
            )
            raise CallerMcpSyncError

        self._bcs_caller_sync.sync_caller_config(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            enabled=mutation.bot_call_type is McpCallType.CALLER,
            source_revision=mutation.revision,
        )

        logger.info(
            "caller_mcp_call_type_updated bot_id=%s server_code=%s call_type=%s "
            "bot_call_type=%s lock_epoch_supplied=%s",
            bot_id,
            server_code,
            normalized_call_type.value,
            mutation.bot_call_type.value,
            lock_epoch is not None,
        )
        return McpCallTypeUpdateResult(
            server_code=server_code,
            call_type=normalized_call_type,
            bot_call_type=mutation.bot_call_type,
        )

    async def update_cli_call_type(
        self,
        *,
        bot_id: str,
        cli_code: str,
        call_type: McpCallType,
        actor_id: str,
        lock_epoch: int | None = None,
        entity_id: str | None = None,
    ) -> CliCallTypeUpdateResult:
        """Persist one CLI override and synchronize the independent Passport scope."""
        started = time.monotonic()
        logger.info(
            "cli_call_type_update_requested bot_id=%s cli_code=%s actor_id=%s "
            "call_type=%s lock_epoch_supplied=%s entity_scoped=%s",
            bot_id,
            cli_code,
            actor_id,
            getattr(call_type, "value", call_type),
            lock_epoch is not None,
            entity_id is not None,
        )
        normalized_call_type = self._parse_call_type(call_type)
        bot = self._get_bot(bot_id, entity_id)
        is_super_admin = self._authorize_call_type_edit(
            bot, bot_id=bot_id, actor_id=actor_id, call_type=normalized_call_type,
            resource_type="cli", resource_code=cli_code,
        )
        engine_type = str(bot["active_engine"])
        effective_cli_codes = self._cli_collector.collect_bot_active_clis(bot)
        if cli_code not in effective_cli_codes:
            logger.warning(
                "cli_call_type_update_failed bot_id=%s cli_code=%s actor_id=%s "
                "phase=validate_cli error_type=%s duration_ms=%s",
                bot_id, cli_code, actor_id, "CliNotFound", int((time.monotonic() - started) * 1000),
            )
            raise CallerCliNotFoundError
        if self._cli_scope_reconciler is None:
            logger.error(
                "cli_call_type_update_failed bot_id=%s cli_code=%s actor_id=%s "
                "phase=scope_reconciler error_type=%s duration_ms=%s",
                bot_id, cli_code, actor_id, "Unavailable", int((time.monotonic() - started) * 1000),
            )
            raise CallerCliSyncError
        effective_server_codes = set(self._effective_mcps(bot))
        lock_key = f"{bot_id}:{stable_resource_owner_id(bot)}"
        # COSEC: the target entity's lock is independent of the editing actor.
        lock = self._lock_repository.get_by_key(lock_key)
        if (lock_epoch is None and lock is not None) or (
            lock_epoch is not None
            and (lock is None or lock.holder_user_id != actor_id or lock.id != lock_epoch)
        ):
            logger.warning(
                "cli_call_type_update_failed bot_id=%s cli_code=%s actor_id=%s "
                "phase=lock error_type=%s lock_epoch_supplied=%s duration_ms=%s",
                bot_id, cli_code, actor_id, "LockEpochInvalid", lock_epoch is not None,
                int((time.monotonic() - started) * 1000),
            )
            raise CallerLockEpochError
        try:
            mutation = self._repository.replace_draft_cli_call_type(
                bot_pk=int(bot["id"]),
                engine_type=engine_type,
                cli_code=cli_code,
                call_type=normalized_call_type,
                modifier_id=actor_id,
                lock_key=lock_key,
                lock_holder_user_id=actor_id,
                lock_epoch=lock_epoch,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                collect_effective_cli_codes=self._cli_collector.collect_bot_active_clis,
                # COSEC: clients cannot supply this internal authorization.
                allow_owner_transition=(
                    normalized_call_type is McpCallType.OWNER
                    and is_super_admin
                ),
            )
        except CallerIdentityLockMismatchError as exc:
            logger.warning(
                "cli_call_type_update_failed bot_id=%s cli_code=%s actor_id=%s "
                "phase=persist error_type=%s duration_ms=%s",
                bot_id, cli_code, actor_id, type(exc).__name__,
                int((time.monotonic() - started) * 1000),
            )
            raise CallerLockEpochError from exc
        except CallerIdentityEngineChangedError as exc:
            logger.warning(
                "cli_call_type_update_failed bot_id=%s cli_code=%s actor_id=%s "
                "phase=persist error_type=%s duration_ms=%s",
                bot_id, cli_code, actor_id, type(exc).__name__,
                int((time.monotonic() - started) * 1000),
            )
            raise CallerIdentityReadOnlyError from exc
        try:
            await asyncio.to_thread(
                self._cli_scope_reconciler.ensure_cli_grants,
                bot=bot,
                items=[{
                    "cli_code": cli_code, "cli_name": cli_code, "cli_desc": "",
                    "identity_mode": normalized_call_type.value,
                }],
                require_draft_identity=True,
            )
        except Exception as exc:
            self._compensate_cli_after_sync_failure(
                bot=bot,
                bot_id=bot_id,
                cli_code=cli_code,
                engine_type=engine_type,
                mutation=mutation,
                actor_id=actor_id,
                lock_epoch=lock_epoch,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                started=started,
            )
            logger.error(
                "cli_call_type_update_failed bot_id=%s cli_code=%s actor_id=%s "
                "phase=update_scope error_type=%s lock_epoch_supplied=%s duration_ms=%s",
                bot_id, cli_code, actor_id, type(exc).__name__, lock_epoch is not None,
                int((time.monotonic() - started) * 1000),
            )
            raise CallerCliSyncError from exc
        self._bcs_caller_sync.sync_caller_config(
            bot_id=bot_id,
            owner_id=str(bot["owner_id"]),
            enabled=mutation.bot_call_type is McpCallType.CALLER,
            source_revision=mutation.caller_config_revision,
        )
        logger.info(
            "cli_call_type_update_succeeded bot_id=%s cli_code=%s actor_id=%s "
            "call_type=%s bot_call_type=%s lock_epoch_supplied=%s duration_ms=%s",
            bot_id, cli_code, actor_id, normalized_call_type.value, mutation.bot_call_type.value,
            lock_epoch is not None, int((time.monotonic() - started) * 1000),
        )
        return CliCallTypeUpdateResult(
            cli_code=cli_code,
            call_type=normalized_call_type,
            bot_call_type=mutation.bot_call_type,
        )

    def _effective_mcps(
        self, bot: Mapping[str, Any], *, committed: bool = False,
    ) -> dict[str, dict[str, Any]]:
        read_options = {"committed_bot": bot} if committed else {}
        active_mcps = self._mcp_provider.collect_bot_active_mcps(
            entity_id=str(bot["entity_id"]),
            bot_id=str(bot["bot_id"]),
            user_id=str(bot["owner_id"]),
            entity_type=str(bot.get("entity_type") or "staff"),
            engine_type=str(bot["active_engine"]),
            **read_options,
        )
        return {
            str(item["server_code"]): dict(item)
            for item in active_mcps
            if isinstance(item, Mapping) and item.get("server_code")
        }

    def recompute_after_cli_change(self, bot: Mapping[str, Any]) -> None:
        """Refresh effective Caller mode after a committed capability change."""
        if bot.get("bot_type") != "service":
            return

        self._mcp_provider.synchronize_bot_installations(
            bot_id=str(bot["bot_id"]), entity_id=str(bot["entity_id"]),
        )

        def collect(locked_bot: Mapping[str, Any]) -> tuple[set[str], set[str]]:
            return (
                set(self._effective_mcps(locked_bot, committed=True)),
                self._cli_collector.collect_bot_active_clis(locked_bot),
            )

        result = self._repository.recompute_draft_call_type(
            bot_pk=int(bot["id"]), collect_effective_codes=collect,
        )
        if result is not None:
            call_type, revision, owner_id = result
            try:
                self._bcs_caller_sync.sync_caller_config(
                    bot_id=str(bot["bot_id"]), owner_id=owner_id,
                    enabled=call_type is McpCallType.CALLER, source_revision=revision,
                )
            except CallerBcsSyncError:
                logger.warning("caller_config_bcs_sync_after_cli_change_failed bot_id=%s", bot["bot_id"])

    def get_context(
        self,
        *,
        bot_id: str,
        actor_id: str,
        stage: CallerIdentityStage,
        publish_id: int | None = None,
        entity_id: str | None = None,
    ) -> CallerContext:
        """Return draft MCP/CLI overrides and the Bot aggregate for an authorized user."""
        normalized_stage = CallerIdentityStage(stage)
        bot, is_owner = self._authorize_read(bot_id, actor_id, entity_id)
        engine_type = str(bot["active_engine"])
        mcp_call_types = dict(
            self._repository.list_draft_call_types(
                int(bot["id"]),
                engine_type,
            )
        )
        cli_call_types = dict(
            self._repository.list_draft_cli_call_types(
                int(bot["id"]),
                engine_type,
            )
        )
        return CallerContext(
            capability=CALLER_IDENTITY_CAPABILITY,
            stage=normalized_stage,
            publish_id=publish_id,
            bot_call_type=self._bot_call_type(bot),
            mcp_call_types=mcp_call_types,
            cli_call_types=cli_call_types,
            editable=(
                is_owner
                and normalized_stage is CallerIdentityStage.DRAFT
                and inherited_identity_source(bot) is None
                and self._can_edit_draft(bot, actor_id)
            ),
        )

    def get_bot_call_type(
        self,
        bot_id: str,
        stage: CallerIdentityStage,
        publish_id: int | None = None,
        entity_id: str | None = None,
    ) -> McpCallType:
        """Provide marketplace callers the aggregate without resource enumeration."""
        del stage, publish_id
        return self._bot_call_type(self._get_bot(bot_id, entity_id))

    def is_caller_bot(
        self,
        bot_id: str,
        stage: CallerIdentityStage,
        publish_id: int | None = None,
        entity_id: str | None = None,
    ) -> bool:
        return (
            self.get_bot_call_type(bot_id, stage, publish_id, entity_id)
            is McpCallType.CALLER
        )

    def get_iam_token_context(
        self,
        bot_id: str,
        stage: CallerIdentityStage,
        publish_id: int | None = None,
        entity_id: str | None = None,
        is_test_exchange: bool = False,
    ) -> CallerIamTokenContext:
        """Resolve whether the IAM request should execute the Caller branch."""
        if is_test_exchange and get_current_env() == "prod":
            logger.warning(
                "caller_test_exchange_rejected bot_id=%s reason=production_environment",
                bot_id,
            )
            raise CallerIdentityPermissionError
        bot = self._get_bot(bot_id, entity_id)
        resolved_stage = CallerIdentityStage(stage)
        # COSEC: temporary browser testing only bypasses the Bot type and
        # aggregate call-type lookup/gates. Exact Bot resolution, ACTIVE state and
        # the downstream IAM/Passport/runtime validations remain mandatory.
        bot_call_type = (
            McpCallType.OWNER if is_test_exchange else self._bot_call_type(bot)
        )
        should_exchange = (
            bot.get("status") == "ACTIVE"
            and (
                is_test_exchange
                or (
                    bot.get("bot_type") == "service"
                    and bot_call_type is McpCallType.CALLER
                )
            )
        )
        binding_id = (
            bot.get("binding_id")
            if resolved_stage is CallerIdentityStage.DRAFT
            else None
        )
        if (
            not isinstance(binding_id, int)
            or isinstance(binding_id, bool)
            or binding_id <= 0
        ):
            binding_id = None
        logger.info(
            "caller_iam_context_resolved bot_id=%s stage=%s caller=%s "
            "test_exchange=%s entity_scoped=%s draft_binding_available=%s",
            bot_id,
            resolved_stage.value,
            should_exchange,
            is_test_exchange,
            entity_id is not None,
            binding_id is not None,
        )
        return CallerIamTokenContext(
            entity_id=stable_resource_owner_id(bot),
            bot_id=bot_id,
            owner_id=str(bot.get("owner_id") or "") or None,
            stage=resolved_stage,
            publish_id=publish_id,
            bot_call_type=bot_call_type,
            should_exchange_caller_token=should_exchange,
            binding_id=binding_id,
            shared_teclaw_runtime=(
                should_exchange
                and not is_test_exchange
                and bot.get("active_engine") == "teclaw"
            ),
        )

    def authorize_iam_token_exchange(
        self,
        *,
        caller_user_id: str,
        owner_user_id: str,
        is_test_exchange: bool,
    ) -> None:
        """Restrict the temporary test-exchange path to the Bot owner."""
        if is_test_exchange and caller_user_id != owner_user_id:
            logger.warning(
                "caller_test_exchange_rejected reason=not_owner",
            )
            raise CallerIdentityPermissionError

    def exchange_caller_identity(
        self,
        *,
        iam_token: str,
        caller_user_id: str,
        bot_id: str,
        owner_user_id: str,
        token_provider: CallerTokenProviderProtocol,
        runtime_updater: CallerRuntimeUpdaterProtocol,
        stage: str,
        publish_id: int | None,
        entity_id: str | None = None,
        binding_id: int | None = None,
        is_test_exchange: bool = False,
        session_key: str | None = None,
        caller_token: CallerToken | None = None,
        force_runtime_refresh: bool = False,
    ) -> None:
        """Exchange and install the Caller credential for one chat request."""
        self._session_validator.validate(bot_id=bot_id, owner_id=owner_user_id, caller_user_id=caller_user_id, binding_id=binding_id, stage=stage, session_key=session_key)
        token_reused = caller_token is not None
        if caller_token is None:
            caller_token = self.exchange_caller_token(
                iam_token=iam_token,
                caller_user_id=caller_user_id,
                bot_id=bot_id,
                owner_user_id=owner_user_id,
                token_provider=token_provider,
            )
        runtime_update_kwargs: dict[str, Any] = {
            "bot_id": bot_id,
            "owner_user_id": owner_user_id,
            "caller_user_id": caller_user_id,
            "caller_token": caller_token,
            "stage": stage,
            "publish_id": publish_id,
            "entity_id": entity_id,
        }
        if isinstance(binding_id, int) and not isinstance(binding_id, bool) and binding_id > 0:
            runtime_update_kwargs["binding_id"] = binding_id
        if session_key is not None:
            runtime_update_kwargs["session_key"] = session_key
        if is_test_exchange:
            # The HTTP adapter restricts this temporary path to a non-production
            # Bot owner. BaaS needs the marker only to accept a personal Bot for
            # that controlled end-to-end test.
            runtime_update_kwargs["is_test_exchange"] = True
        if force_runtime_refresh:
            runtime_update_kwargs["force_runtime_refresh"] = True
        logger.info(
            "caller_runtime_update_requested bot_id=%s stage=%s test_exchange=%s token_reused=%s force_runtime_refresh=%s",
            bot_id,
            stage,
            is_test_exchange,
            token_reused,
            force_runtime_refresh,
        )
        runtime_updater.update_caller_identity(
            **runtime_update_kwargs,
        )

    def exchange_caller_token(
        self,
        *,
        iam_token: str,
        caller_user_id: str,
        bot_id: str,
        owner_user_id: str,
        token_provider: CallerTokenProviderProtocol,
    ) -> CallerToken:
        """Exchange one opaque Caller token for the current IAM request."""
        return token_provider.exchange(
            auth_context=AuthContext(user_id=caller_user_id),
            iam_token=iam_token,
            bot_id=bot_id,
            owner_user_id=owner_user_id,
            task_metadata=CALLER_CHAT_TASK,
        )

    def _compensate_after_sync_failure(
        self,
        *,
        bot: Mapping[str, Any],
        bot_id: str,
        server_code: str,
        engine_type: str,
        mutation: Any,
        effective_server_codes: set[str],
        effective_cli_codes: set[str],
        actor_id: str,
        lock_epoch: int | None,
    ) -> None:
        try:
            compensation = self._repository.compensate_draft_call_type(
                bot_pk=int(bot["id"]),
                engine_type=engine_type,
                server_code=server_code,
                previous_explicit_call_type=mutation.previous_explicit_call_type,
                modifier_id=actor_id,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                collect_effective_cli_codes=self._cli_collector.collect_bot_active_clis,
                expected_revision=mutation.revision,
                lock_key=f"{bot_id}:{stable_resource_owner_id(bot)}",
                lock_holder_user_id=actor_id,
                lock_epoch=lock_epoch,
            )
            logger.warning(
                "caller_agent_principal_sync_compensated bot_id=%s server_code=%s "
                "applied=%s revision=%s",
                bot_id,
                server_code,
                compensation.applied,
                compensation.revision,
            )
        except Exception as exc:
            logger.error(
                "caller_agent_principal_sync_compensation_failed bot_id=%s "
                "server_code=%s error_type=%s",
                bot_id,
                server_code,
                type(exc).__name__,
            )

    def _compensate_cli_after_sync_failure(
        self,
        *,
        bot: Mapping[str, Any],
        bot_id: str,
        cli_code: str,
        engine_type: str,
        mutation: Any,
        actor_id: str,
        lock_epoch: int | None,
        effective_server_codes: set[str],
        effective_cli_codes: set[str],
        started: float,
    ) -> None:
        try:
            applied = self._repository.compensate_draft_cli_call_type(
                bot_pk=int(bot["id"]),
                engine_type=engine_type,
                cli_code=cli_code,
                previous_explicit_call_type=mutation.previous_explicit_call_type,
                modifier_id=actor_id,
                expected_revision=mutation.revision,
                expected_caller_config_revision=mutation.caller_config_revision,
                lock_key=f"{bot_id}:{stable_resource_owner_id(bot)}",
                lock_holder_user_id=actor_id,
                lock_epoch=lock_epoch,
                effective_server_codes=effective_server_codes,
                effective_cli_codes=effective_cli_codes,
                collect_effective_cli_codes=self._cli_collector.collect_bot_active_clis,
            )
            logger.warning(
                "cli_call_type_update_compensated bot_id=%s cli_code=%s actor_id=%s "
                "applied=%s lock_epoch_supplied=%s duration_ms=%s",
                bot_id,
                cli_code,
                actor_id,
                applied,
                lock_epoch is not None,
                int((time.monotonic() - started) * 1000),
            )
        except Exception as exc:
            logger.error(
                "cli_call_type_update_compensation_failed bot_id=%s cli_code=%s "
                "actor_id=%s error_type=%s lock_epoch_supplied=%s duration_ms=%s",
                bot_id,
                cli_code,
                actor_id,
                type(exc).__name__,
                lock_epoch is not None,
                int((time.monotonic() - started) * 1000),
            )

    def _authorize_read(
        self,
        bot_id: str,
        actor_id: str,
        entity_id: str | None,
    ) -> tuple[Mapping[str, Any], bool]:
        bot = self._get_bot(bot_id, entity_id)
        is_owner = str(bot.get("owner_id") or "") == actor_id
        if is_owner:
            return bot, True
        if self._collaborator_service is not None:
            # Gate-aligned adjudication: the operable ladder (explicit row,
            # then the Space-derived grant, then the COSEC revocation recheck)
            # answers the same question the operator gates answer, so a
            # Space member no longer passes the gate and 404s one call later,
            # and an editor removed from the Space is refused here as there.
            # Fails closed on a lookup blip, like ``bot_access``/``gate.py``:
            # the direction of the guess decides what a database outage does.
            try:
                level = resolve_operable_permission_level(
                    self._collaborator_service,
                    bot=bot,
                    user_id=actor_id,
                    owner_id=str(bot.get("owner_id") or ""),
                    env=str(bot["env"]),
                )
            except Exception:
                logger.warning(
                    "[caller_identity] operable-level lookup failed for "
                    "bot=%s user=%s; refusing the read",
                    bot.get("bot_id"),
                    actor_id,
                )
                raise CallerIdentityPermissionError from None
            if level < PermissionLevel.MEMBER:
                raise CallerIdentityPermissionError
            return bot, False
        collaborator = self._collaborator_repository.get_by_bot_and_user(
            int(bot["id"]),
            actor_id,
            str(bot["env"]),
        )
        if collaborator is None:
            raise CallerIdentityPermissionError
        return bot, False

    def _get_bot(
        self,
        bot_id: str,
        entity_id: str | None = None,
    ) -> Mapping[str, Any]:
        return load_bot(self._bot_repository, bot_id=bot_id, entity_id=entity_id)

    def _holds_lock(self, bot: Mapping[str, Any], actor_id: str) -> bool:
        lock = self._lock_repository.get_by_key(f"{bot['bot_id']}:{stable_resource_owner_id(bot)}")
        return lock is not None and lock.holder_user_id == actor_id

    def _can_edit_draft(self, bot: Mapping[str, Any], actor_id: str) -> bool:
        """Permit an owner when no collaboration lock has been created yet."""
        lock = self._lock_repository.get_by_key(f"{bot['bot_id']}:{stable_resource_owner_id(bot)}")
        return lock is None or lock.holder_user_id == actor_id

    @staticmethod
    def _bot_call_type(bot: Mapping[str, Any]) -> McpCallType:
        try:
            return McpCallType.parse(bot.get("call_type"))
        except (TypeError, ValueError) as exc:
            raise CallerCallTypeInvalidError from exc

    @staticmethod
    def _parse_call_type(value: object) -> McpCallType:
        try:
            return McpCallType.parse(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise CallerCallTypeInvalidError from exc


__all__ = ["CallerIdentityService"]
