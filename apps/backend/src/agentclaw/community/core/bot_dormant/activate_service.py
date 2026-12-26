"""ActivateBotService — reactivate a RECYCLED bot.

Flow:
  1. Fetch the exact owner-scoped personal managed-cloud Bot.
  2. ACTIVE / REACTIVATING → typed idempotent result.
  3. Other non-RECYCLED states → BotInvalidLifecycleStateError.
  4. RECYCLED → update_status(REACTIVATING) + spawn background thread
                      that calls passport unfreeze, verifies the runtime token,
                      then starts the bot;
                      on failure rolls back: passport freeze + RECYCLED.
"""
from __future__ import annotations

import threading
import time

from injector import inject

from agentclaw.community.core.bot_dormant.protocols import BotServiceProtocol
from agentclaw.community.core.bot_dormant.types import BotLifecycleResult
from agentclaw.community.core.bot_management.services.bot_service import (
    BotInvalidLifecycleStateError,
    BotNotFoundError,
    BotOperationNotAllowedError,
)
from agentclaw.community.core.repository.protocols.bot.recycle import (
    BotRecycleRepositoryProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.passport import PassportError, PassportPlugin
from agentclaw.community.utils.avernet_tenant import bind_current_avernet_tenant


logger = get_logger()

# Bounded backoff between unfreeze retries after a transient plugin failure.
# Unfreeze is an idempotent state-set (bring the credential online), and the
# REACTIVATING claim lease (15 min) tolerates the few seconds this adds.
_UNFREEZE_RETRY_DELAYS = (1.0, 2.0)


def validate_activation(bot, is_teclaw):
    """Domain admission, also applied to the locked row before an atomic claim."""
    from agentclaw.community.core.bot_management.engines.registry import assert_lifecycle_mutable

    if bot.get("bot_type") != "personal":
        raise BotOperationNotAllowedError("dormant activation only supports personal bots")
    if is_teclaw(bot.get("active_engine")):
        raise BotOperationNotAllowedError("teclaw bots use their engine-owned lifecycle")
    assert_lifecycle_mutable(bot)
    if bot.get("status") not in {"ACTIVE", "REACTIVATING", "RECYCLED"}:
        raise BotInvalidLifecycleStateError(
            bot_id=bot["bot_id"], current_status=str(bot.get("status") or "UNKNOWN"),
        )


class ActivateBotService:
    """Start the existing asynchronous reactivation orchestration."""

    @inject
    def __init__(
        self,
        bot_service: BotServiceProtocol,
        passport_plugin: PassportPlugin,
        activation_control: BotRecycleRepositoryProtocol | None = None,
    ):
        self._bot_service = bot_service
        self._passport = passport_plugin
        self._activation_control = activation_control

    def activate(
        self,
        *,
        bot_id: str,
        owner_id: str,
        owner_name: str | None = None,
    ) -> BotLifecycleResult:
        """Activate a RECYCLED bot.

        Returns the current lifecycle state and whether this call changed it.
        Raises ``BotNotFoundError`` if the bot does not exist and
        ``BotInvalidLifecycleStateError`` for unsupported current states.
        """
        bot = self._bot_service.get_bot(bot_id=bot_id, user_id=owner_id)
        if not bot:
            logger.warning(
                "[activate] bot not found bot_id=%s user_id=%s",
                bot_id, owner_id,
            )
            raise BotNotFoundError(f"bot not found: {bot_id}")

        validate_activation(bot, self._bot_service.is_teclaw_bot)
        status = bot.get("status")
        claim_id: str | None = None
        if self._activation_control is not None:
            status, claimed, claim_id = self._activation_control.claim_activation(
                bot_id, owner_id
            )
            if not claimed:
                return BotLifecycleResult(bot_id=bot_id, owner_id=owner_id, status=status, changed=False)
            # The atomic claim, not the earlier service read, owns admission.
            status = "RECYCLED"
        logger.info(
            "[activate] request bot_id=%s user_id=%s status=%s nick_name=%s",
            bot_id, owner_id, status, owner_name,
        )

        # Both serving and in-progress Bots are idempotent, without side effects.
        if status in {"ACTIVE", "REACTIVATING"}:
            if status == "REACTIVATING":
                logger.info(
                    "[activate] already reactivating bot_id=%s user_id=%s",
                    bot_id, owner_id,
                )
            return BotLifecycleResult(
                bot_id=bot_id,
                owner_id=owner_id,
                status=status,
                changed=False,
            )

        # Transition to REACTIVATING synchronously so the caller gets a loading state.
        logger.info(
            "[activate] update status to REACTIVATING bot_id=%s user_id=%s",
            bot_id, owner_id,
        )
        if self._activation_control is None:
            self._bot_service.update_status(
                bot_id=bot_id, user_id=owner_id, status="REACTIVATING"
            )

        # Launch background task: unfreeze passport → start_bot; rollback on failure.
        try:
            thread = threading.Thread(
                target=bind_current_avernet_tenant(self._reactivate_async),
                args=(bot_id, owner_id, owner_name or owner_id, claim_id),
                daemon=True,
            )
            thread.start()
        except Exception:
            self._rollback(bot_id, owner_id, freeze=False, claim_id=claim_id)
            raise
        logger.info(
            "[activate] background reactivation dispatched bot_id=%s user_id=%s",
            bot_id, owner_id,
        )
        return BotLifecycleResult(
            bot_id=bot_id,
            owner_id=owner_id,
            status="REACTIVATING",
            changed=True,
        )

    def _owns_live_claim(
        self,
        bot_id: str,
        user_id: str,
        claim_id: str | None,
    ) -> bool:
        if self._activation_control is None:
            return True
        if claim_id is None:
            return False
        return self._activation_control.verify_activation_claim(
            bot_id, user_id, claim_id
        )

    def _begin_start_fenced(
        self,
        bot_id: str,
        user_id: str,
        claim_id: str | None,
    ) -> bool:
        if self._activation_control is None:
            return True
        if claim_id is None:
            return False
        return self._activation_control.begin_activation_start(
            bot_id, user_id, claim_id
        )

    def _unfreeze_passport_with_retry(
        self,
        bot_id: str,
        user_id: str,
    ) -> None:
        """Unfreeze the Bot passport, retrying bounded transient failures.

        The credential-online RPC behind ``unfreeze_agent_passport`` can time
        out transiently (a single ~3 s timeout was observed in prod while every
        other call that week succeeded). Unfreeze is an idempotent state-set,
        so a bounded backoff degrades such a blip gracefully instead of failing
        the whole reactivation. Only the plugin contract failure
        (``PassportError``) is retried; anything else is a code defect and
        fails fast to the existing rollback.
        """
        attempts = 1 + len(_UNFREEZE_RETRY_DELAYS)
        last_error: PassportError | None = None
        for attempt in range(attempts):
            if attempt:
                time.sleep(_UNFREEZE_RETRY_DELAYS[attempt - 1])
            try:
                self._passport.unfreeze_agent_passport(
                    bot_id=bot_id,
                    owner_workno=user_id,
                    reason="manual reactivate",
                )
                return
            except PassportError as e:
                last_error = e
                logger.warning(
                    "[activate] passport unfreeze attempt failed "
                    "attempt=%s bot_id=%s user_id=%s: %s",
                    attempt, bot_id, user_id, e,
                )
        assert last_error is not None
        raise last_error

    def _reactivate_async(
        self,
        bot_id: str,
        user_id: str,
        nick_name: str,
        claim_id: str | None = None,
    ) -> None:
        """Background task: unfreeze passport then start the bot."""
        if not self._owns_live_claim(bot_id, user_id, claim_id):
            logger.warning(
                "[activate] claim superseded or expired before unfreeze "
                "bot_id=%s user_id=%s",
                bot_id, user_id,
            )
            return

        try:
            logger.info(
                "[activate] passport unfreeze start bot_id=%s user_id=%s",
                bot_id, user_id,
            )
            self._unfreeze_passport_with_retry(bot_id, user_id)
            logger.info(
                "[activate] passport unfreeze success bot_id=%s user_id=%s",
                bot_id, user_id,
            )
            if not self._owns_live_claim(bot_id, user_id, claim_id):
                logger.warning(
                    "[activate] claim superseded or expired after unfreeze "
                    "bot_id=%s user_id=%s",
                    bot_id, user_id,
                )
                return
            if self._activation_control is not None:
                try:
                    self._activation_control.clear_passport_freeze_marker(
                        bot_id, user_id
                    )
                except Exception:
                    logger.warning(
                        "[activate] failed to clear passport freeze marker "
                        "bot_id=%s user_id=%s",
                        bot_id,
                        user_id,
                    )
        except Exception as e:
            logger.error(
                "[activate] passport unfreeze failed bot_id=%s: %s", bot_id, e
            )
            self._rollback(bot_id, user_id, freeze=False, claim_id=claim_id)
            return

        try:
            logger.info(
                "[activate] passport token verify start bot_id=%s user_id=%s",
                bot_id,
                user_id,
            )
            token = self._passport.query_token(
                bot_id=bot_id,
                owner_workno=user_id,
            )
            if not token:
                raise PassportError("passport token is unavailable after unfreeze")
            logger.info(
                "[activate] passport token verify success bot_id=%s user_id=%s",
                bot_id,
                user_id,
            )
            if not self._begin_start_fenced(bot_id, user_id, claim_id):
                logger.warning(
                    "[activate] claim superseded or expired before start_bot "
                    "bot_id=%s user_id=%s",
                    bot_id, user_id,
                )
                return
            # start_bot internally calls apply_device; on success sets status=ACTIVE.
            logger.info(
                "[activate] start_bot start bot_id=%s user_id=%s nick_name=%s",
                bot_id, user_id, nick_name,
            )
            self._bot_service.start_bot(
                bot_id=bot_id, user_id=user_id, nick_name=nick_name
            )
            logger.info(
                "[activate] start_bot dispatched bot_id=%s user_id=%s",
                bot_id, user_id,
            )
        except Exception as e:
            logger.error(
                "[activate] start_bot failed bot_id=%s: %s", bot_id, e
            )
            self._rollback(bot_id, user_id, freeze=True, claim_id=claim_id)

    def _rollback(
        self,
        bot_id: str,
        user_id: str,
        *,
        freeze: bool,
        claim_id: str | None = None,
    ) -> None:
        from contextlib import nullcontext
        control = self._activation_control
        if control is not None:
            if claim_id is None:
                return
            guard = control.activation_rollback(bot_id, user_id, claim_id=claim_id)
        else:
            guard = nullcontext(True)
        with guard as allowed:
            if not allowed:
                return
            if freeze:
                try:
                    self._passport.freeze_agent_passport(
                        bot_id=bot_id, owner_workno=user_id, reason="reactivate rollback",
                    )
                except Exception:
                    logger.warning("[activate] Passport rollback failed bot_id=%s", bot_id)
            if control is None:
                self._bot_service.update_status(bot_id=bot_id, user_id=user_id, status="RECYCLED")
