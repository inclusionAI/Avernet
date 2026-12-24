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
    creation_window,
    due_action,
    history_due,
    history_probe_action,
    intervention_id,
    latest_message_at,
    stale_message_due,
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


@pytest.mark.parametrize(
    ("status", "seconds", "expected"),
    [
        (S.RUNNING, 600, None),
        (S.RUNNING, 601, K.MISSING_WORK_INTERVENTION),
        (S.RUNNING, 3600, K.MISSING_WORK_INTERVENTION),
        (S.RUNNING, 3601, K.STALE_WORK_INTERVENTION),
        (S.CREATE, 7201, None),
        (S.REVIEWING, 7201, None),
        (S.RUN_FINISHED, 7201, None),
    ],
)
def test_history_probe_selects_the_longest_applicable_rule(status, seconds, expected):
    assert (
        history_probe_action(
            status,
            now=NOW,
            state_entered_at=NOW - timedelta(seconds=seconds),
        )
        is expected
    )


@pytest.mark.parametrize("seconds", [599, 600, 601, 3601])
def test_missing_work_rule_stays_due_after_one_hour(seconds):
    assert history_due(
        S.RUNNING,
        now=NOW,
        state_entered_at=NOW - timedelta(seconds=seconds),
        kind=K.MISSING_WORK_INTERVENTION,
    ) is (K.MISSING_WORK_INTERVENTION if seconds > 600 else None)


@pytest.mark.parametrize("seconds", [3599, 3600, 3601])
def test_stale_work_rule_requires_strictly_over_one_hour(seconds):
    assert history_due(
        S.RUNNING,
        now=NOW,
        state_entered_at=NOW - timedelta(seconds=seconds),
        kind=K.STALE_WORK_INTERVENTION,
    ) is (K.STALE_WORK_INTERVENTION if seconds > 3600 else None)


@pytest.mark.parametrize("seconds", [1799, 1800, 1801])
def test_stale_message_age_is_strictly_over_thirty_minutes(seconds):
    assert stale_message_due(
        now=NOW, latest_message_at=NOW - timedelta(seconds=seconds)
    ) is (seconds > 1800)


def test_latest_message_time_uses_newest_parseable_record_regardless_of_order():
    newest = NOW - timedelta(minutes=5)
    assert latest_message_at(
        [
            {"created_at": (NOW - timedelta(minutes=40)).isoformat()},
            {"timestamp": int(newest.timestamp() * 1000)},
            {"created_at": "not-a-time"},
        ]
    ) == newest
    assert latest_message_at([{"role": "user"}, None, "ignored"]) is None


def test_latest_message_time_accepts_naive_iso_as_utc():
    assert latest_message_at([{"gmt_create": "2026-12-04T05:30:00"}]) == (
        NOW - timedelta(minutes=30)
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
