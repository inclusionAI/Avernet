"""Service backing /api/internal/dormant/* endpoints.

list_pending:
    - Returns send_status='pending' AND dry_run=0 rows ordered by gmt_create ASC
    - Warn rows older than 24h are marked send_status='cancelled' (stale) and
      not returned.
    - Recycle rows before policy.gate_effective_from or older than 72h
      (RECYCLE_STALE_TTL_HOURS) are marked send_status='cancelled' (stale)
      before push-scope filtering so historical backlog rows cannot resurface
      on full rollout.
    - Respects scan_policy.push_scope ('allowlist' default | 'all') and
      push_allowlist_owners. When push_scope='allowlist' and allowlist is empty,
      returns an empty list; non-allowlisted rows remain pending until
      superseded or stale.
    - For recycle notifications, joins ac_bots (scoped to current env,
      avernet_tenant, and is_delete=0, newest by gmt_modified DESC, id DESC)
      and filters out rows whose bot is missing or status is no longer
      'RECYCLED' (the user already activated). These filtered rows are marked
      send_status='cancelled' in the same call so they never appear again.

mark_sent:
    - Pending rows transition to 'sent' (success=True, clears error_msg) or
      'failed' (success=False, records error_msg).
    - Failed rows promoted on a subsequent successful retry (success=True)
      transition to 'sent' and clear error_msg — except stale 'warn' rows older
      than WARN_STALE_TTL_HOURS (24h), which return 'already_resolved' so
      delayed retries cannot backdate _first_warn_dt(). failed + success=False
      is always an idempotent 'already_resolved' no-op.
    - Terminal rows ('sent', 'cancelled') always return 'already_resolved'
      without mutating state.
    - success=False without error_msg raises ValueError (the router translates
      to 400).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from injector import inject
from sqlalchemy import or_

from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.protocols import BotServiceProtocol
from agentclaw.community.core.bot_dormant.scan_policy import (
    DormantScanPolicyService,
    PUSH_SCOPE_ALL,
)
from agentclaw.community.core.bot_dormant.sqlite_models import DormantNotifyLog
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.log import get_logger

logger = get_logger()

WARN_STALE_TTL_HOURS = 24
RECYCLE_STALE_TTL_HOURS = 72


class DormantInternalService:
    """Pull pending dormant notifications and accept send results from the
    in-container notify-sender bot."""

    @inject
    def __init__(
        self,
        db: DatabasePlugin,
        bot_service: BotServiceProtocol,
        scan_policy: DormantScanPolicyService,
    ) -> None:
        self._db = db
        self._bot_service = bot_service
        self._scan_policy = scan_policy

    def list_pending(
        self,
        *,
        limit: int = 200,
        dt: Optional[str] = None,
        include_dry_run: bool = False,
    ) -> list[dict]:
        """Return notify_log rows ready for sending.

        Side effects:
          - Warn rows older than 24h are marked ``send_status='cancelled'``
            (``error_msg='stale: warn older than 24h'``) and not returned.
          - Recycle rows created before ``policy.gate_effective_from`` or older
            than ``RECYCLE_STALE_TTL_HOURS`` (72h) are marked
            ``send_status='cancelled'`` and not returned.
          - Recycle rows whose bot is no longer RECYCLED get
            ``send_status='cancelled'`` and are not returned.

        Grayscale push scope:
          - Reads ``scan_policy.get_policy()``.
          - When ``push_scope != 'all'`` (default ``'allowlist'``), only rows
            whose ``owner_id`` is in ``push_allowlist_owners`` are returned;
            an empty allowlist returns ``[]``. Non-allowlisted rows remain
            ``pending`` so newer warns or the 24h TTL converge them naturally.
        """
        policy = self._scan_policy.get_policy()
        now = utc_now_naive()
        stale_cutoff = now - timedelta(hours=WARN_STALE_TTL_HOURS)

        with self._db.orm_session() as session:
            # 1. Converge stale pending warns (> 24h) before push-scope filtering.
            stale_q = session.query(DormantNotifyLog).filter(
                DormantNotifyLog.send_status == "pending",
                DormantNotifyLog.notify_type == "warn",
                DormantNotifyLog.gmt_create < stale_cutoff,
            )
            if not include_dry_run:
                stale_q = stale_q.filter(DormantNotifyLog.dry_run == 0)
            if dt:
                stale_q = stale_q.filter(DormantNotifyLog.dt == dt)
            stale_rows: list[DormantNotifyLog] = stale_q.all()
            for stale_row in stale_rows:
                stale_row.send_status = "cancelled"
                stale_row.error_msg = "stale: warn older than 24h"
                logger.info(
                    "[DormantInternalService.list_pending] cancelled stale warn "
                    "id=%s bot_id=%s owner_id=%s gmt_create=%s",
                    stale_row.id,
                    stale_row.bot_id,
                    stale_row.owner_id,
                    stale_row.gmt_create,
                )

            # 1b. Converge pre-cutover and stale pending recycles (> 72h) via
            # bulk UPDATE before push-scope filtering so historical backlog rows
            # can never resurface when switching push_scope from allowlist to all.
            recycle_ttl_cutoff = now - timedelta(hours=RECYCLE_STALE_TTL_HOURS)
            if policy.gate_effective_from is not None:
                pre_cutover_q = session.query(DormantNotifyLog).filter(
                    DormantNotifyLog.send_status == "pending",
                    DormantNotifyLog.notify_type == "recycle",
                    DormantNotifyLog.gmt_create < policy.gate_effective_from,
                )
                if not include_dry_run:
                    pre_cutover_q = pre_cutover_q.filter(DormantNotifyLog.dry_run == 0)
                if dt:
                    pre_cutover_q = pre_cutover_q.filter(DormantNotifyLog.dt == dt)
                pre_cutover_cnt = pre_cutover_q.update(
                    {
                        DormantNotifyLog.send_status: "cancelled",
                        DormantNotifyLog.error_msg: (
                            "stale: recycle before gate_effective_from"
                        ),
                    },
                    synchronize_session=False,
                )
                if pre_cutover_cnt > 0:
                    logger.info(
                        "[DormantInternalService.list_pending] cancelled %d "
                        "pre-cutover pending recycle rows (before %s)",
                        pre_cutover_cnt,
                        policy.gate_effective_from,
                    )

            stale_recycle_q = session.query(DormantNotifyLog).filter(
                DormantNotifyLog.send_status == "pending",
                DormantNotifyLog.notify_type == "recycle",
                DormantNotifyLog.gmt_create < recycle_ttl_cutoff,
            )
            if not include_dry_run:
                stale_recycle_q = stale_recycle_q.filter(DormantNotifyLog.dry_run == 0)
            if dt:
                stale_recycle_q = stale_recycle_q.filter(DormantNotifyLog.dt == dt)
            stale_recycle_cnt = stale_recycle_q.update(
                {
                    DormantNotifyLog.send_status: "cancelled",
                    DormantNotifyLog.error_msg: (
                        f"stale: recycle older than {RECYCLE_STALE_TTL_HOURS}h"
                    ),
                },
                synchronize_session=False,
            )
            if stale_recycle_cnt > 0:
                logger.info(
                    "[DormantInternalService.list_pending] cancelled %d "
                    "stale pending recycle rows (older than %dh)",
                    stale_recycle_cnt,
                    RECYCLE_STALE_TTL_HOURS,
                )

            # 2. Enforce push_scope allowlist (fail-safe: empty allowlist => []).
            if policy.push_scope != PUSH_SCOPE_ALL and not policy.push_allowlist_owners:
                session.commit()
                return []

            q = session.query(DormantNotifyLog).filter(
                DormantNotifyLog.send_status == "pending",
            )
            if not include_dry_run:
                q = q.filter(DormantNotifyLog.dry_run == 0)
            if dt:
                q = q.filter(DormantNotifyLog.dt == dt)
            if policy.push_scope != PUSH_SCOPE_ALL:
                q = q.filter(
                    DormantNotifyLog.owner_id.in_(policy.push_allowlist_owners)
                )
            q = q.order_by(DormantNotifyLog.gmt_create.asc()).limit(limit)
            rows: list[DormantNotifyLog] = q.all()

            current_env = get_current_env()
            current_tenant = get_current_avernet_tenant()
            result: list[dict] = []
            for row in rows:
                # Recycle gate: skip + cancel if bot no longer RECYCLED.
                # Match by (bot_id, owner_id, env, is_delete=0, avernet_tenant)
                # with deterministic newest-row ordering — ac_bots is shared
                # across pre/prod and retains soft-deleted rows, and
                # bot_id='default' is per-owner.
                if row.notify_type == "recycle":
                    bot = (
                        session.query(BotModel)
                        .filter(
                            BotModel.bot_id == row.bot_id,
                            BotModel.owner_id == row.owner_id,
                            BotModel.env == current_env,
                            BotModel.is_delete == 0,
                            BotModel.avernet_tenant == current_tenant,
                        )
                        .order_by(BotModel.gmt_modified.desc(), BotModel.id.desc())
                        .first()
                    )
                    if bot is None or bot.status != "RECYCLED":
                        row.send_status = "cancelled"
                        row.error_msg = (
                            "recycle gate: bot.status is no longer RECYCLED"
                        )
                        logger.info(
                            "[DormantInternalService.list_pending] cancelled "
                            "recycle notify id=%s bot_id=%s owner_id=%s env=%s (status=%s)",
                            row.id, row.bot_id, row.owner_id, current_env,
                            (bot.status if bot else "MISSING"),
                        )
                        continue

                result.append({
                    "id": row.id,
                    "bot_id": row.bot_id,
                    "entity_id": row.entity_id,
                    "notify_target": row.notify_target,
                    "notify_type": row.notify_type,
                    "notify_source": row.notify_source,
                    "content": row.content,
                    "enqueued_at": (
                        row.gmt_create.isoformat()
                        if isinstance(row.gmt_create, datetime)
                        else str(row.gmt_create) if row.gmt_create else None
                    ),
                })

            session.commit()  # persist cancelled rows
            return result

    def mark_sent(
        self,
        *,
        notify_log_id: int,
        success: bool,
        error_msg: Optional[str] = None,
    ) -> str:
        """Update send_status. Returns one of:
          - 'sent'              : success=True, row was pending, or failed within
                                  the 24h warn TTL (any age for non-warn) → set to
                                  sent (clears error_msg)
          - 'failed'            : success=False (error_msg required), row was pending → set to failed
          - 'already_resolved'  : row is terminal (sent/cancelled), stale failed warn
                                  older than 24h, or failed with success=False → no-op
          - 'not_found'         : row id does not exist

        Raises ValueError when success=False but error_msg missing.
        """
        if not success and not error_msg:
            raise ValueError("error_msg is required when success=False")

        with self._db.orm_session() as session:
            if success:
                updated = (
                    session.query(DormantNotifyLog)
                    .filter(
                        DormantNotifyLog.id == notify_log_id,
                        DormantNotifyLog.send_status == "pending",
                    )
                    .update(
                        {
                            DormantNotifyLog.send_status: "sent",
                            DormantNotifyLog.error_msg: None,
                        },
                        synchronize_session=False,
                    )
                )
                if updated > 0:
                    session.commit()
                    return "sent"

                warn_cutoff = utc_now_naive() - timedelta(hours=WARN_STALE_TTL_HOURS)
                promoted = (
                    session.query(DormantNotifyLog)
                    .filter(
                        DormantNotifyLog.id == notify_log_id,
                        DormantNotifyLog.send_status == "failed",
                        or_(
                            DormantNotifyLog.notify_type != "warn",
                            DormantNotifyLog.gmt_create >= warn_cutoff,
                        ),
                    )
                    .update(
                        {
                            DormantNotifyLog.send_status: "sent",
                            DormantNotifyLog.error_msg: None,
                        },
                        synchronize_session=False,
                    )
                )
                if promoted > 0:
                    logger.info(
                        "[DormantInternalService.mark_sent] promoted failed -> sent: id=%s",
                        notify_log_id,
                    )
                    session.commit()
                    return "sent"
            else:
                updated = (
                    session.query(DormantNotifyLog)
                    .filter(
                        DormantNotifyLog.id == notify_log_id,
                        DormantNotifyLog.send_status == "pending",
                    )
                    .update(
                        {
                            DormantNotifyLog.send_status: "failed",
                            DormantNotifyLog.error_msg: error_msg,
                        },
                        synchronize_session=False,
                    )
                )
                if updated > 0:
                    session.commit()
                    return "failed"

            current_row = (
                session.query(
                    DormantNotifyLog.send_status,
                    DormantNotifyLog.notify_type,
                    DormantNotifyLog.gmt_create,
                )
                .filter(DormantNotifyLog.id == notify_log_id)
                .first()
            )
            if current_row is None:
                return "not_found"

            current_status, current_type, current_created = current_row
            if success and current_status == "failed" and current_type == "warn":
                logger.warning(
                    "[DormantInternalService.mark_sent] refusing stale failed warn "
                    "promotion: id=%s gmt_create=%s (older than %dh)",
                    notify_log_id,
                    current_created,
                    WARN_STALE_TTL_HOURS,
                )
            else:
                logger.warning(
                    "[DormantInternalService.mark_sent] idempotent no-op: "
                    "id=%s already in send_status=%s",
                    notify_log_id,
                    current_status,
                )
            return "already_resolved"
