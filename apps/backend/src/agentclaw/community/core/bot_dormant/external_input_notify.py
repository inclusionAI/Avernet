"""Notification enqueue helpers for external_input governance rows.

Extracted from ``service.py`` so the dormant service file stays below the
architecture line-count cap; behaviour is unchanged.
"""
from __future__ import annotations

from datetime import date

from agentclaw.community.core.bot_dormant.notify_log import (
    commit_notify_log_idempotent,
)
from agentclaw.community.core.bot_dormant.sqlite_models import (
    DormantExternalInput,
    DormantNotifyLog,
)
from agentclaw.community.core.bot_dormant.templates import (
    render_external_fallback,
)
from agentclaw.community.log import get_logger


logger = get_logger()


def enqueue_external_warn(
    session,
    row: DormantExternalInput,
    bot_name: str,
    owner_id: str,
    dry_run: bool,
    *,
    action_link_pattern: str,
) -> None:
    """Enqueue a warn notification for an external_input row.

    Content priority: row.notify_content (verbatim) → render_external_fallback.
    dry_run 透传到 notify_log，让 pending-notifications 默认不会拉到预发数据。
    """
    dt_str = date.today().strftime("%Y%m%d")
    content = row.notify_content or render_external_fallback(
        bot_name=bot_name or row.bot_id,
        governance_source=row.governance_source,
        governance_dimension=row.governance_dimension,
        reason=row.reason,
        bot_id=row.bot_id,
        action_link_pattern=action_link_pattern,
    )
    log_row = DormantNotifyLog(
        bot_id=row.bot_id,
        owner_id=owner_id,
        entity_id=None,
        notify_type="warn",
        notify_target=owner_id,
        notify_source="external_input",
        content=content,
        dt=dt_str,
        send_status="pending",
        dry_run=1 if dry_run else 0,
    )
    log_row, created = commit_notify_log_idempotent(session, log_row)
    logger.info(
        "[dormant.enqueue] event=%s notify_log_id=%s "
        "notify_type=warn notify_source=external_input "
        "bot_id=%s owner_id=%s dry_run=%s",
        "notify_enqueued" if created else "notify_already_exists",
        log_row.id if log_row is not None else None,
        row.bot_id, owner_id, dry_run,
    )


def enqueue_external_recycle(
    session,
    row: DormantExternalInput,
    bot_name: str,
    owner_id: str,
    dry_run: bool,
    *,
    action_link_pattern: str,
) -> None:
    """Enqueue the final recycle notification for an external_input row."""
    dt_str = date.today().strftime("%Y%m%d")
    content = row.notify_content or render_external_fallback(
        bot_name=bot_name or row.bot_id,
        governance_source=row.governance_source,
        governance_dimension=row.governance_dimension,
        reason=row.reason,
        bot_id=row.bot_id,
        action_link_pattern=action_link_pattern,
    )
    log_row = DormantNotifyLog(
        bot_id=row.bot_id,
        owner_id=owner_id,
        entity_id=None,
        notify_type="recycle",
        notify_target=owner_id,
        notify_source="external_input",
        content=content,
        dt=dt_str,
        send_status="pending",
        dry_run=1 if dry_run else 0,
    )
    log_row, created = commit_notify_log_idempotent(session, log_row)
    logger.info(
        "[dormant.enqueue] event=%s notify_log_id=%s "
        "notify_type=recycle notify_source=external_input "
        "bot_id=%s owner_id=%s dry_run=%s",
        "notify_enqueued" if created else "notify_already_exists",
        log_row.id if log_row is not None else None,
        row.bot_id, owner_id, dry_run,
    )
