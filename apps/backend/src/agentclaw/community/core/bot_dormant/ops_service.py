"""Ops-only helpers for manually exercising dormant-bot lifecycle paths."""
from __future__ import annotations

import uuid

from injector import inject

from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.service import Candidate, DormantBotService
from agentclaw.community.core.bot_dormant.recycle_service import (
    RecycleBotService,
    RecycleReleaseFailed,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.utils.env_utils import get_current_env


logger = get_logger()


class DormantOpsService:
    """Small operations facade that reuses the production dormant recycle path."""

    @inject
    def __init__(
        self,
        dormant_service: DormantBotService,
        passport_plugin: PassportPlugin,
        recycle_service: RecycleBotService,
    ) -> None:
        self._dormant_service = dormant_service
        self._passport = passport_plugin
        self._recycle_service = recycle_service

    def unfreeze_passport_one(
        self,
        *,
        bot_id: str,
        owner_id: str,
        reason: str,
    ) -> dict:
        """Bring one Bot passport online without changing Bot lifecycle state."""
        logger.info(
            "[dormant.ops.unfreeze_passport_one] event=start "
            "bot_id=%s owner_id=%s reason=%s",
            bot_id,
            owner_id,
            reason,
        )
        try:
            self._passport.unfreeze_agent_passport(
                bot_id=bot_id,
                owner_workno=owner_id,
                reason=reason,
            )
        except Exception:
            logger.exception(
                "[dormant.ops.unfreeze_passport_one] event=failed "
                "bot_id=%s owner_id=%s reason=%s",
                bot_id,
                owner_id,
                reason,
            )
            raise
        logger.info(
            "[dormant.ops.unfreeze_passport_one] event=done "
            "bot_id=%s owner_id=%s reason=%s",
            bot_id,
            owner_id,
            reason,
        )
        return {
            "bot_id": bot_id,
            "owner_id": owner_id,
            "status": "passport_online",
        }

    def recycle_one(
        self,
        *,
        bot_id: str,
        owner_id: str,
        dry_run: bool = True,
        reason: str | None = None,
    ) -> dict:
        """Preview one Bot, or recycle through the engine-selected path."""
        run_id = f"manual-recycle-{uuid.uuid4()}"
        recycle_result = None
        if not dry_run:
            try:
                recycle_result = self._recycle_service.submit(
                    bot_id=bot_id, owner_id=owner_id, request_id=run_id,
                    source="manual_ops", reason=reason,
                )
            except RecycleReleaseFailed as exc:
                try:
                    with self._dormant_service._db.orm_session() as err_session:
                        self._dormant_service._write_audit(
                            err_session,
                            run_id=run_id,
                            bot_id=bot_id,
                            owner_id=owner_id,
                            check_result="error",
                            action_taken="skipped",
                            days_inactive=None,
                            dry_run=False,
                            error_msg=str(exc)[:512],
                            source="manual_ops",
                        )
                except Exception:
                    logger.exception(
                        "[dormant.ops.recycle_one] failed to write release error audit "
                        "run_id=%s bot_id=%s",
                        run_id,
                        bot_id,
                    )
                raise
            if recycle_result["operation_id"] is not None:
                logger.info(
                    "[dormant.ops.recycle_one] event=accepted operation_id=%s "
                    "bot_id=%s owner_id=%s phase=%s changed=%s",
                    recycle_result["operation_id"], bot_id, owner_id,
                    recycle_result["phase"], recycle_result["changed"],
                )
                return {**recycle_result, "run_id": recycle_result["operation_id"], "dry_run": False}
            if not recycle_result["changed"]:
                return {**recycle_result, "run_id": run_id, "dry_run": False}

        logger.info(
            "[dormant.ops.recycle_one] event=start run_id=%s bot_id=%s "
            "owner_id=%s dry_run=%s reason=%s",
            run_id, bot_id, owner_id, dry_run, reason,
        )
        with self._dormant_service._db.orm_session() as session:
            env = get_current_env()
            bot = (
                session.query(BotModel)
                .filter(
                    BotModel.bot_id == bot_id,
                    BotModel.owner_id == owner_id,
                    BotModel.is_delete == 0,
                    BotModel.env == env,
                )
                .order_by(BotModel.gmt_modified.desc(), BotModel.id.desc())
                .first()
            )
            if bot is None:
                logger.warning(
                    "[dormant.ops.recycle_one] event=missing_bot run_id=%s "
                    "bot_id=%s owner_id=%s",
                    run_id, bot_id, owner_id,
                )
                raise ValueError(f"bot not found: bot_id={bot_id} owner_id={owner_id}")

            # Real submissions have already passed shared admission. Dry-run
            # keeps the old preview validation and has no lifecycle side effects.
            if dry_run:
                status = getattr(bot, "status", None)
                bot_type = getattr(bot, "bot_type", None)
                if status != "ACTIVE":
                    logger.warning(
                        "[dormant.ops.recycle_one] event=invalid_status run_id=%s "
                        "bot_id=%s owner_id=%s status=%s",
                        run_id, bot_id, owner_id, status,
                    )
                    raise ValueError(
                        f"only ACTIVE bot can be manually recycled, current: {status}"
                    )
                if bot_type != "personal":
                    logger.warning(
                        "[dormant.ops.recycle_one] event=invalid_bot_type run_id=%s "
                        "bot_id=%s owner_id=%s bot_type=%s",
                        run_id, bot_id, owner_id, bot_type,
                    )
                    raise ValueError(
                        f"only personal bot can be manually recycled, current: {bot_type}"
                    )
                self._recycle_service.ensure_supported(bot.to_dict())
            now = utc_now_naive()
            gmt_create = getattr(bot, "gmt_create", None) or now
            candidate = Candidate(
                bot_id=bot.bot_id,
                entity_id=bot.entity_id,
                owner_id=bot.owner_id,
                bot_name=bot.bot_name,
                gmt_create=gmt_create,
            )
            self._dormant_service._enqueue_recycle(
                session, candidate, 0, dry_run, now=now,
            )
            self._dormant_service._write_audit(
                session,
                run_id=run_id,
                bot_id=bot_id,
                owner_id=owner_id,
                check_result="inactive",
                action_taken="recycled",
                days_inactive=None,
                dry_run=dry_run,
                source="manual_ops",
            )
        result = {
            **(recycle_result or {}),
            "run_id": run_id,
            "bot_id": bot_id,
            "owner_id": owner_id,
            "dry_run": dry_run,
            "status": "dry_run_recycled" if dry_run else "recycled",
        }
        logger.info(
            "[dormant.ops.recycle_one] event=done run_id=%s bot_id=%s "
            "owner_id=%s dry_run=%s status=%s",
            run_id, bot_id, owner_id, dry_run, result["status"],
        )
        return result
