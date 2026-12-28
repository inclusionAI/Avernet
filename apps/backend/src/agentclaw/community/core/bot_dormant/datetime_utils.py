"""Datetime parsing and cooldown-day helpers for the bot-dormant scan.

Extracted from ``service.py`` to keep that module focused on the dormant
lifecycle (Rule 9 — single responsibility).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from agentclaw.community.log import get_logger


logger = get_logger()

COOLDOWN_JITTER_TOLERANCE = timedelta(minutes=10)


def utc_now_naive() -> datetime:
    """Return current UTC time as a naive datetime.

    This is the canonical clock for dormant governance comparisons and explicit
    ``gmt_create`` writes so Python and DB timestamps stay on the same baseline.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def parse_dt(ts: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string to a naive UTC datetime, or None.

    Timezone-aware strings (e.g. ``...Z`` or ``...+08:00``) are converted to
    UTC before stripping ``tzinfo``. Naive strings are treated as UTC.
    """
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    logger.warning("[dormant.datetime_utils] Cannot parse datetime: %s", ts)
    return None


def max_datetime(*dts: datetime | None) -> datetime | None:
    """Return the latest non-None datetime in *dts, or None if all are None."""
    valid = [d for d in dts if d is not None]
    return max(valid) if valid else None


def compute_cooldown_days(
    now: datetime,
    first_warn_dt: datetime | None,
    *,
    jitter_tolerance: timedelta = COOLDOWN_JITTER_TOLERANCE,
) -> int:
    """Compute elapsed cooldown days since the first delivered warn.

    Adds ``jitter_tolerance`` (default 10 minutes) so small daily cron
    start-time jitter (e.g. Day 0 at 03:00:01 vs Day 2 at 03:00:00) does
    not truncate ``(now - first_warn_dt).days`` down by a full day.
    """
    if first_warn_dt is None or now <= first_warn_dt:
        return 0
    return max(0, (now - first_warn_dt + jitter_tolerance).days)
