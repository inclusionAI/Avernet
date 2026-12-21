"""Helpers for writing dormant notification rows."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.bot_dormant.datetime_utils import utc_now_naive
from agentclaw.community.core.bot_dormant.sqlite_models import DormantNotifyLog


def _upgrade_dry_run_row(existing: DormantNotifyLog, incoming: DormantNotifyLog) -> bool:
    """Upgrade a same-day dry_run=1 row in-place when a real scan arrives."""
    if getattr(existing, "dry_run", 0) == 1 and getattr(incoming, "dry_run", 0) == 0:
        existing.dry_run = 0
        existing.send_status = "pending"
        existing.content = incoming.content
        existing.error_msg = None
        existing.gmt_create = incoming.gmt_create or utc_now_naive()
        return True
    return False


def commit_notify_log_idempotent(
    session, log_row: DormantNotifyLog,
) -> tuple[DormantNotifyLog | None, bool]:
    """Commit a notify_log row, treating the daily unique key as idempotent.

    If a same-day ``dry_run=1`` row already occupies the unique key and the
    incoming row is real (``dry_run=0``), upgrade that row in-place to
    ``dry_run=0`` / ``pending`` with refreshed content and timestamp.

    Returns:
        ``(row, True)`` when a new row was inserted or a dry-run row was
        upgraded in-place; ``(existing, False)`` when an existing row kept
        idempotency.
    """
    if log_row.gmt_create is None:
        log_row.gmt_create = utc_now_naive()
    key = {
        "bot_id": log_row.bot_id,
        "owner_id": log_row.owner_id,
        "dt": log_row.dt,
        "notify_type": log_row.notify_type,
    }
    session.add(log_row)
    try:
        session.commit()
        return log_row, True
    except IntegrityError as exc:
        session.rollback()
        if not _is_notify_unique_violation(exc):
            raise
        existing = session.query(DormantNotifyLog).filter_by(**key).first()
        if existing is not None and _upgrade_dry_run_row(existing, log_row):
            session.commit()
            return existing, True
        return existing, False


def _is_notify_unique_violation(exc: IntegrityError) -> bool:
    orig = exc.orig if getattr(exc, "orig", None) is not None else exc
    msg = str(orig).lower()
    return (
        "uk_bot_owner_dt_type" in msg
        or "ac_bot_dormant_notify_log.bot_id" in msg
    )


def flush_notify_log_idempotent(
    session, log_row: DormantNotifyLog, *, upgrade_dry_run: bool = False,
) -> bool:
    """Insert under a savepoint; never commit or roll back the caller's work."""
    if log_row.gmt_create is None:
        log_row.gmt_create = utc_now_naive()
    key = {name: getattr(log_row, name) for name in ("bot_id", "owner_id", "dt", "notify_type")}
    existing = session.query(DormantNotifyLog).filter_by(**key).first()
    if existing is not None:
        if upgrade_dry_run and _upgrade_dry_run_row(existing, log_row):
            session.flush()
            return True
        return False
    try:
        with session.begin_nested():
            session.add(log_row)
            session.flush()
        return True
    except IntegrityError as exc:
        if not _is_notify_unique_violation(exc):
            raise
        existing = session.query(DormantNotifyLog).filter_by(**key).first()
        if existing is None:
            raise
        if upgrade_dry_run and _upgrade_dry_run_row(existing, log_row):
            session.flush()
            return True
        return False


def recycle_notification(
    *,
    bot_id: str,
    owner_id: str,
    bot_name: str,
    action_link_pattern: str,
    dry_run: bool = False,
    now: datetime | None = None,
) -> DormantNotifyLog:
    """The existing manual/scan copy and daily recipient key."""
    from agentclaw.community.core.bot_dormant.templates import render_recycle

    effective_now = now or utc_now_naive()
    return DormantNotifyLog(
        bot_id=bot_id,
        owner_id=owner_id,
        entity_id=owner_id,
        notify_type="recycle",
        notify_target=owner_id,
        notify_source="internal_scan",
        content=render_recycle(
            bot_name=bot_name or bot_id,
            bot_id=bot_id,
            action_link_pattern=action_link_pattern,
        ),
        dt=effective_now.strftime("%Y%m%d"),
        send_status="pending",
        dry_run=1 if dry_run else 0,
        gmt_create=effective_now,
    )
