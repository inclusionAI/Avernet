"""Datetime parsing helpers for the bot-dormant scan.

Extracted from ``service.py`` to keep that module focused on the dormant
lifecycle (Rule 9 — single responsibility). These are generic ISO-8601
helpers with no dormant-specific state.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func

from agentclaw.community.log import get_logger


logger = get_logger()


def parse_dt(ts: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string to a naive UTC datetime, or None."""
    if not ts:
        return None
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(ts, fmt)
        except ValueError:
            continue
    logger.warning("[dormant.datetime_utils] Cannot parse datetime: %s", ts)
    return None


def max_datetime(*dts: datetime | None) -> datetime | None:
    """Return the latest non-None datetime in *dts, or None if all are None."""
    valid = [d for d in dts if d is not None]
    return max(valid) if valid else None


def find_first_warn_dt(
    session,
    *,
    bot_id: str,
    owner_id: str,
    last_active: datetime,
) -> datetime | None:
    """Return the earliest warn_enqueued audit gmt_create for this bot,
    bounded to the current governance segment.

    Filters:
    - action_taken='warn_enqueued' — only warn records count
    - source='dormant_bot_service' — internal_scan only; external links
      have their own cooldown semantics (see spec)
    - dry_run=0 — dry_run runs are dress rehearsals; the real-mode cooldown
      must start from the first real warn
    - gmt_create > last_active — a user-return resets governance; only warns
      after the last activity timestamp count

    Returns None if no qualifying warn exists (→ caller should enqueue
    a fresh warn this run).
    """
    from agentclaw.community.core.bot_dormant.sqlite_models import DormantCheckAudit

    return (
        session.query(func.min(DormantCheckAudit.gmt_create))
        .filter(
            DormantCheckAudit.bot_id == bot_id,
            DormantCheckAudit.owner_id == owner_id,
            DormantCheckAudit.action_taken == "warn_enqueued",
            DormantCheckAudit.source == "dormant_bot_service",
            DormantCheckAudit.dry_run == 0,
            DormantCheckAudit.gmt_create > last_active,
        )
        .scalar()
    )
