"""Pure G2 supervision policy, shared by reads and locked SQL revalidation."""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from ...errors import ContextCollabValidationError as Invalid
from ...l4_context_primitives.product_status import StatusEnum
from .contracts import HarnessActionKind

COLLET_MAX_AGE = timedelta(hours=12)
WORK_MESSAGES_GRACE = timedelta(minutes=10)
STALE_WORK_RUNTIME = timedelta(hours=1)
STALE_MESSAGE_AGE = timedelta(minutes=30)

_MESSAGE_TIME_FIELDS = (
    "created_at",
    "create_time",
    "timestamp",
    "gmt_create",
    "updated_at",
    "gmt_modified",
    "send_time",
)


def creation_window(now: datetime) -> tuple[datetime, datetime]:
    """Inclusive original-creation window; a new execution never renews it."""
    if now.tzinfo is None:
        raise Invalid("harness clock requires a timezone-aware instant")
    return now - COLLET_MAX_AGE, now


def due_action(
    status: StatusEnum,
    *,
    now: datetime,
    state_entered_at: datetime,
    last_human_at: datetime | None,
    history_check: bool = False,
) -> HarnessActionKind | None:
    """Strict thresholds; missing work uses dispatch age, not human idle time.

    The caller supplies authoritative product facts, not ORM rows. The SQL
    adapter reuses this same policy under the Collet lock before reserving an
    action, so a slow history query cannot authorize work for an old execution.
    """
    if history_check:
        if (
            status is StatusEnum.RUNNING
            and now - state_entered_at > WORK_MESSAGES_GRACE
        ):
            return HarnessActionKind.MISSING_WORK_INTERVENTION
        return None
    since = (
        max(state_entered_at, last_human_at)
        if last_human_at is not None
        else state_entered_at
    )
    idle = now - since
    if status is StatusEnum.CREATE and idle > timedelta(minutes=15):
        return HarnessActionKind.START_INTERVENTION
    if status is StatusEnum.RUNNING:
        if idle > timedelta(hours=6):
            return HarnessActionKind.LONG_RUN_INTERVENTION
        if idle > timedelta(hours=2):
            return HarnessActionKind.ASK_PROGRESS
    return None


def history_probe_action(
    status: StatusEnum,
    *,
    now: datetime,
    state_entered_at: datetime,
) -> HarnessActionKind | None:
    """Select which history-informed rule a RUNNING Stage is old enough for.

    The >1-hour stale-message rule takes precedence over the >10-minute
    missing-work rule during the probe. The caller still decides from the
    returned session history which rule (if any) actually applies.
    """
    if status is not StatusEnum.RUNNING:
        return None
    age = now - state_entered_at
    if age > STALE_WORK_RUNTIME:
        return HarnessActionKind.STALE_WORK_INTERVENTION
    if age > WORK_MESSAGES_GRACE:
        return HarnessActionKind.MISSING_WORK_INTERVENTION
    return None


def history_due(
    status: StatusEnum,
    *,
    now: datetime,
    state_entered_at: datetime,
    kind: HarnessActionKind,
) -> HarnessActionKind | None:
    """Recheck one specific history rule under the Collet lock.

    The missing-work threshold stays applicable at any dispatch age beyond its
    ten-minute grace (including after one hour); the stale-message rule needs
    strictly more than one hour of dispatch age.
    """
    if status is not StatusEnum.RUNNING:
        return None
    age = now - state_entered_at
    if (
        kind is HarnessActionKind.MISSING_WORK_INTERVENTION
        and age > WORK_MESSAGES_GRACE
    ):
        return kind
    if (
        kind is HarnessActionKind.STALE_WORK_INTERVENTION
        and age > STALE_WORK_RUNTIME
    ):
        return kind
    return None


def stale_message_due(*, now: datetime, latest_message_at: datetime) -> bool:
    """Strictly older than thirty minutes; equal instants are not stale."""
    if now.tzinfo is None or latest_message_at.tzinfo is None:
        raise Invalid("stale message clocks must be timezone-aware")
    return now - latest_message_at > STALE_MESSAGE_AGE


def _message_instant(value: object) -> datetime | None:
    if isinstance(value, bool):
        return None
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
    if number is None:
        return None
    # BaaS may expose epoch seconds or milliseconds; magnitudes above 1e11
    # cannot be seconds for any plausible wall clock.
    if abs(number) >= 1e11:
        number /= 1000.0
    try:
        return datetime.fromtimestamp(number, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def latest_message_at(messages: object) -> datetime | None:
    """Latest parseable timestamp across a bounded session-message page.

    Runtime APIs do not guarantee ordering, so callers must inspect the whole
    page. Unparseable records are ignored; a page with no timestamp yields None
    and the stale-message rule fails closed rather than guessing an age.
    """
    if not isinstance(messages, list):
        return None
    latest: datetime | None = None
    for message in messages:
        if not isinstance(message, dict):
            continue
        for field in _MESSAGE_TIME_FIELDS:
            instant = _message_instant(message.get(field))
            if instant is not None and (latest is None or instant > latest):
                latest = instant
    return latest


def intervention_id(
    *,
    scope: Mapping[str, str],
    collet_id: int,
    rollout_id: int,
    stage_id: int,
    state_entry_id: str,
    human_activity_id: str | None,
    kind: HarnessActionKind,
) -> str:
    """Preserve the persisted v1 identity bytes across the G2 ownership move."""
    identity = {
        **scope,
        "collet": collet_id,
        "rollout": rollout_id,
        "stage": stage_id,
        "state_entry": state_entry_id,
        "human_activity": human_activity_id
        if human_activity_id is not None
        else "none",
        "action": kind.value,
    }
    encoded = json.dumps(
        identity,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    return "product-harness-v1:" + sha256(encoded.encode()).hexdigest()


def mode_decision_due(now: datetime, created_at: datetime) -> bool:
    """Deferred decisions have a strict five-minute grace, independent of idle rules."""
    if now.tzinfo is None or created_at.tzinfo is None:
        raise Invalid("mode decision clocks must be timezone-aware")
    return now - created_at > timedelta(minutes=5)
