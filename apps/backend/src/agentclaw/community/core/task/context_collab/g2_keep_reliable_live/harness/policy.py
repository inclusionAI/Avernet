"""Pure G2 supervision policy, shared by reads and locked SQL revalidation."""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from hashlib import sha256

from ...errors import ContextCollabValidationError as Invalid
from ...l4_context_primitives.product_status import StatusEnum
from .contracts import HarnessActionKind

COLLET_MAX_AGE = timedelta(hours=12)
WORK_MESSAGES_GRACE = timedelta(minutes=10)
# A nonempty session that has itself gone quiet: the Stage must have been
# RUNNING for over twenty minutes and its newest message must be over ten
# minutes old before the stale-work retry rule applies.
STALE_WORK_RUN_AGE = timedelta(minutes=20)
STALE_WORK_MESSAGE_AGE = timedelta(minutes=10)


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
    has_messages: bool | None = None,
    last_message_at: datetime | None = None,
) -> HarnessActionKind | None:
    """Strict thresholds; missing work uses dispatch age, not human idle time.

    The caller supplies authoritative product facts, not ORM rows. The SQL
    adapter reuses this same policy under the Collet lock before reserving an
    action, so a slow history query cannot authorize work for an old execution.

    ``history_check`` selects the session-history branch. ``has_messages`` is
    None for the cheap pre-read probe (only the >10-minute dispatch gate), then
    True/False after the remote read. A nonempty-but-stale session is the new
    stale-work retry; recent messages yield no history action, and only an
    empty/unavailable session keeps the missing-work recovery.
    """
    if history_check:
        if status is not StatusEnum.RUNNING:
            return None
        if has_messages is None:
            # Probe before the remote read: is the Stage old enough to inspect?
            if now - state_entered_at > WORK_MESSAGES_GRACE:
                return HarnessActionKind.MISSING_WORK_INTERVENTION
            return None
        if not has_messages:
            if now - state_entered_at > WORK_MESSAGES_GRACE:
                return HarnessActionKind.MISSING_WORK_INTERVENTION
            return None
        # Nonempty history only qualifies when the whole Stage has run for over
        # twenty minutes and the newest work message is itself over ten minutes old.
        if (
            last_message_at is not None
            and now - state_entered_at > STALE_WORK_RUN_AGE
            and now - last_message_at > STALE_WORK_MESSAGE_AGE
        ):
            return HarnessActionKind.STALE_WORK_INTERVENTION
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


def probe_deferral(
    latest_message_at: datetime | None,
    stage_dispatched_at: datetime,
    *,
    has_messages: bool = True,
) -> datetime | None:
    """Earliest instant a remote session-history probe can change the decision.

    A nonempty RUNNING session can only produce a history intervention once the
    stale-work gates pass, so re-reading that history before then is
    deterministic waste. The returned instant is exactly the first moment those
    gates can admit an action::

        max(latest_message_at + STALE_WORK_MESSAGE_AGE,
            stage_dispatched_at + STALE_WORK_RUN_AGE)

    ``has_messages=False`` covers an empty session or an exhausted read; those
    keep the existing immediate claim path and therefore defer nothing. A
    nonempty session without a parseable timestamp is dated conservatively at
    the Stage-runtime gate because it can never prove staleness.
    """
    if stage_dispatched_at.tzinfo is None:
        raise Invalid("probe deferral requires a timezone-aware dispatch instant")
    if not has_messages:
        return None
    if latest_message_at is None:
        return stage_dispatched_at + STALE_WORK_RUN_AGE
    if latest_message_at.tzinfo is None:
        raise Invalid("probe deferral requires a timezone-aware message instant")
    return max(
        latest_message_at + STALE_WORK_MESSAGE_AGE,
        stage_dispatched_at + STALE_WORK_RUN_AGE,
    )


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
