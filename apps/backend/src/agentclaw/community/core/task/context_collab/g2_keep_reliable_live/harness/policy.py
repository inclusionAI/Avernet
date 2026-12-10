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
