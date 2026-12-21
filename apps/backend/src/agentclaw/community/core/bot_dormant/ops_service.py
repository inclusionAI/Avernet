"""Ops-only helpers for manually exercising dormant-bot lifecycle paths."""
from __future__ import annotations

import uuid

from injector import inject

from agentclaw.community.core.bot_dormant.service import DormantBotService
from agentclaw.community.core.bot_dormant.recycle_service import (
    RecycleBotService,
    RecycleReleaseFailed,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.passport import PassportPlugin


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
                    self._dormant_service.record_manual_recycle_error(
                        run_id=run_id,
                        bot_id=bot_id,
                        owner_id=owner_id,
                        error_msg=str(exc),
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
        self._dormant_service.record_manual_recycle(
            run_id=run_id,
            bot_id=bot_id,
            owner_id=owner_id,
            dry_run=dry_run,
            validate_dry_run=self._recycle_service.ensure_supported,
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
