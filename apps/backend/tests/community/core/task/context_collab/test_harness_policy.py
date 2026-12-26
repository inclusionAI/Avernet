"""Pure G2 recovery policy; no SQL, provider or product service is needed."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.policy import (
    STALE_WORK_MESSAGE_AGE,
    STALE_WORK_RUN_AGE,
    WORK_MESSAGES_GRACE,
    creation_window,
    due_action,
    intervention_id,
    probe_deferral,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    canonical,
)

NOW = datetime(2026, 12, 4, 6, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("status", "seconds", "expected"),
    [
        (S.CREATE, 900, None),
        (S.CREATE, 901, K.START_INTERVENTION),
        (S.RUNNING, 7200, None),
        (S.RUNNING, 7201, K.ASK_PROGRESS),
        (S.RUNNING, 21600, K.ASK_PROGRESS),
        (S.RUNNING, 21601, K.LONG_RUN_INTERVENTION),
        (S.REVIEWING, 21601, None),
        (S.RUN_FINISHED, 21601, None),
    ],
)
def test_idle_thresholds_and_priority(status, seconds, expected):
    assert (
        due_action(
            status,
            now=NOW,
            state_entered_at=NOW - timedelta(seconds=seconds),
            last_human_at=None,
        )
        is expected
    )


@pytest.mark.parametrize("seconds", [599, 600, 601])
def test_missing_work_uses_strict_dispatch_age_not_recent_human_input(seconds):
    assert due_action(
        S.RUNNING,
        now=NOW,
        state_entered_at=NOW - timedelta(seconds=seconds),
        last_human_at=NOW - timedelta(seconds=1),
        history_check=True,
    ) is (K.MISSING_WORK_INTERVENTION if seconds > 600 else None)


@pytest.mark.parametrize("status", [S.CREATE, S.REVIEWING, S.RUN_FINISHED])
def test_missing_work_never_targets_nonrunning_execution(status):
    assert (
        due_action(
            status,
            now=NOW,
            state_entered_at=NOW - timedelta(hours=7),
            last_human_at=None,
            history_check=True,
        )
        is None
    )


@pytest.mark.parametrize("seconds", [599, 600, 601])
def test_empty_history_keeps_the_strict_ten_minute_missing_work_grace(seconds):
    assert due_action(
        S.RUNNING,
        now=NOW,
        state_entered_at=NOW - timedelta(seconds=seconds),
        last_human_at=None,
        history_check=True,
        has_messages=False,
    ) is (K.MISSING_WORK_INTERVENTION if seconds > 600 else None)


@pytest.mark.parametrize(
    ("run_seconds", "message_seconds", "expected"),
    [
        (1199, 601, None),
        (1200, 600, None),
        (1200, 601, None),
        (1201, 599, None),
        (1201, 600, None),
        (1201, 601, K.STALE_WORK_INTERVENTION),
        (3600, 601, K.STALE_WORK_INTERVENTION),
    ],
)
@pytest.mark.parametrize("human_seconds", [None, 1])
def test_stale_work_needs_over_twenty_minutes_and_a_message_over_ten_minutes_old(
    run_seconds, message_seconds, expected, human_seconds
):
    assert (
        due_action(
            S.RUNNING,
            now=NOW,
            state_entered_at=NOW - timedelta(seconds=run_seconds),
            last_human_at=(
                NOW - timedelta(seconds=human_seconds)
                if human_seconds is not None
                else None
            ),
            history_check=True,
            has_messages=True,
            last_message_at=NOW - timedelta(seconds=message_seconds),
        )
        is expected
    )


def test_recent_nonempty_history_is_not_treated_as_missing_work():
    assert (
        due_action(
            S.RUNNING,
            now=NOW,
            state_entered_at=NOW - timedelta(hours=2),
            last_human_at=None,
            history_check=True,
            has_messages=True,
            last_message_at=NOW - timedelta(minutes=1),
        )
        is None
    )


def test_undated_nonempty_history_never_falls_back_to_missing_work():
    assert (
        due_action(
            S.RUNNING,
            now=NOW,
            state_entered_at=NOW - timedelta(hours=2),
            last_human_at=None,
            history_check=True,
            has_messages=True,
            last_message_at=None,
        )
        is None
    )


@pytest.mark.parametrize("status", [S.CREATE, S.REVIEWING, S.RUN_FINISHED])
def test_stale_work_never_targets_nonrunning_execution(status):
    assert (
        due_action(
            status,
            now=NOW,
            state_entered_at=NOW - timedelta(hours=7),
            last_human_at=None,
            history_check=True,
            has_messages=True,
            last_message_at=NOW - timedelta(hours=1),
        )
        is None
    )


@pytest.mark.parametrize("recent", ["dispatch", "human"])
def test_ordinary_idle_clock_uses_later_dispatch_or_human_input(recent):
    old, new = NOW - timedelta(hours=7), NOW - timedelta(minutes=1)
    assert (
        due_action(
            S.RUNNING,
            now=NOW,
            state_entered_at=new if recent == "dispatch" else old,
            last_human_at=new if recent == "human" else old,
        )
        is None
    )


def test_creation_window_is_inclusive_and_requires_an_aware_clock():
    assert creation_window(NOW) == (NOW - timedelta(hours=12), NOW)
    with pytest.raises(ContextCollabValidationError, match="timezone-aware"):
        creation_window(NOW.replace(tzinfo=None))


def identity(**changes):
    return intervention_id(
        **{
            "scope": {"avernet_tenant": "tenant", "env": "test"},
            "collet_id": 1,
            "rollout_id": 2,
            "stage_id": 3,
            "state_entry_id": "dispatch:1",
            "human_activity_id": None,
            "kind": K.MISSING_WORK_INTERVENTION,
            **changes,
        }
    )


def test_identity_preserves_existing_claim_bytes():
    # Frozen from the old L6 identity builder, before the ownership refactor.
    assert identity() == (
        "product-harness-v1:"
        "8298b2571f7a8ff111c404424fd3c529b9080c9eaf22041f075b3bc958f8f0cb"
    )
    assert identity() == identity()


@pytest.mark.parametrize("human", [None, "human:1"])
def test_identity_encoding_matches_legacy_product_codec_including_unicode(human):
    scope = {"avernet_tenant": "租户", "env": "test"}
    legacy = {
        **scope,
        "collet": 1,
        "rollout": 2,
        "stage": 3,
        "state_entry": "dispatch:1",
        "human_activity": human or "none",
        "action": K.MISSING_WORK_INTERVENTION.value,
    }
    assert identity(scope=scope, human_activity_id=human) == (
        "product-harness-v1:" + sha256(canonical(legacy).encode()).hexdigest()
    )


@pytest.mark.parametrize(
    "change",
    [
        {"scope": {"avernet_tenant": "other", "env": "test"}},
        {"scope": {"avernet_tenant": "tenant", "env": "online"}},
        {"collet_id": 4},
        {"rollout_id": 4},
        {"stage_id": 4},
        {"state_entry_id": "dispatch:2"},
        {"human_activity_id": "human:1"},
        {"kind": K.ASK_PROGRESS},
    ],
)
def test_identity_separates_each_execution_scope_human_epoch_and_action(change):
    assert identity(**change) != identity()


def test_probe_deferral_constants_match_the_stale_work_grace():
    assert WORK_MESSAGES_GRACE == timedelta(minutes=10)
    assert STALE_WORK_MESSAGE_AGE == WORK_MESSAGES_GRACE
    assert STALE_WORK_RUN_AGE == timedelta(minutes=20)


@pytest.mark.parametrize(
    ("run_seconds", "message_seconds", "expected_seconds"),
    [
        # message clock wins: newest message +10min is later than dispatch +20min
        (15 * 60, 60, 9 * 60),
        (20 * 60, 60, 9 * 60),
        # run clock wins: an old message is already past its quiet grace
        (15 * 60, 30 * 60, 5 * 60),
        (25 * 60, 30 * 60, -5 * 60),
        # both clocks already behind now: the later (least past) still wins
        (60 * 60, 60 * 60, -40 * 60),
    ],
)
def test_probe_deferral_returns_the_later_of_message_and_run_clocks(
    run_seconds, message_seconds, expected_seconds
):
    dispatch = NOW - timedelta(seconds=run_seconds)
    message = NOW - timedelta(seconds=message_seconds)
    assert probe_deferral(
        has_messages=True,
        last_message_at=message,
        state_entered_at=dispatch,
    ) == NOW + timedelta(seconds=expected_seconds)


def test_probe_deferral_undated_nonempty_falls_back_to_dispatch_plus_twenty():
    dispatch = NOW - timedelta(minutes=5)
    assert probe_deferral(
        has_messages=True,
        last_message_at=None,
        state_entered_at=dispatch,
    ) == dispatch + timedelta(minutes=20)


@pytest.mark.parametrize("has_messages", [None, False])
def test_probe_deferral_empty_or_unavailable_keeps_the_immediate_claim_path(
    has_messages,
):
    assert (
        probe_deferral(
            has_messages=has_messages,
            last_message_at=None,
            state_entered_at=NOW - timedelta(hours=1),
        )
        is None
    )


def test_probe_deferral_requires_aware_clocks():
    with pytest.raises(ContextCollabValidationError, match="timezone-aware"):
        probe_deferral(
            has_messages=True,
            last_message_at=NOW,
            state_entered_at=NOW.replace(tzinfo=None),
        )
    with pytest.raises(ContextCollabValidationError, match="timezone-aware"):
        probe_deferral(
            has_messages=True,
            last_message_at=NOW.replace(tzinfo=None),
            state_entered_at=NOW,
        )
