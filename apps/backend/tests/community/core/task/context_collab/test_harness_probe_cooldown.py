"""Process-local probe cooldown for nonempty fresh RUNNING sessions."""

import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessAction,
    HarnessActionKind as K,
    WorkHistory,
    action_audit_payload,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
    _PROBE_COOLDOWN_BUDGET_BYTES,
    _PROBE_COOLDOWN_CAPACITY,
    _PROBE_COOLDOWN_ENTRY_MAX_BYTES,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.policy import (
    intervention_id,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)

NOW = datetime(2026, 12, 4, 6, tzinfo=timezone.utc)
ROUTE = SessionRoute(
    provider="openapi_bot",
    session_id="session-1",
    bot_id="worker",
    owner_id="owner",
    lifecycle_stage="online",
    run_id="run-1",
)


def action(action_id: str, *, dispatched_at: datetime) -> HarnessAction:
    return HarnessAction(
        action_id,
        1,
        2,
        3,
        K.MISSING_WORK_INTERVENTION,
        "z_design",
        dispatched_at,
        ROUTE,
    )


class FakeRepository:
    def __init__(self, *, pages, probe=None):
        self.pages = list(pages)
        self.probe = probe
        self.scan_calls = 0
        self.claim_calls = 0
        self.claim_stale_calls = 0

    def scan(self, after_id, limit, now):
        page = self.pages[min(self.scan_calls, len(self.pages) - 1)]
        self.scan_calls += 1
        return list(page)

    def history_candidate(self, collet_id, now):
        return self.probe

    def claim(self, collet_id, now, *, expected=None):
        self.claim_calls += 1
        return None

    def claim_stale(self, collet_id, now, *, expected, last_message_at):
        self.claim_stale_calls += 1
        return None

    def is_current(self, action, now):
        return True

    def finish(self, action, outcome, detail):
        raise AssertionError("no action should be sent in cooldown tests")


def harness(repo, delivery, now):
    return ColletHarness(
        repo,
        SimpleNamespace(interactive=AsyncMock()),
        delivery,
        clock=lambda: now[0],
    )


@pytest.mark.asyncio
async def test_same_epoch_defers_remote_read_but_still_runs_sql_claim():
    now = [NOW]
    repo = FakeRepository(
        pages=[[1], [1]],
        probe=action("epoch-a", dispatched_at=NOW - timedelta(minutes=11)),
    )
    delivery = AsyncMock()
    delivery.get_session_messages.return_value = [
        {"role": "assistant", "content": "working"}
    ]
    h = harness(repo, delivery, now)

    assert (await h.run_once())["skipped"] == 1
    assert (await h.run_once())["skipped"] == 1

    assert delivery.get_session_messages.await_count == 1
    # Deferral skips only the remote read; the ordinary idle claim still runs.
    assert repo.claim_calls == 2


@pytest.mark.asyncio
async def test_new_dispatch_or_human_epoch_resumes_probing():
    now = [NOW]
    repo = FakeRepository(
        pages=[[1], [1]],
        probe=action("epoch-a", dispatched_at=NOW - timedelta(minutes=11)),
    )
    delivery = AsyncMock()
    delivery.get_session_messages.return_value = [
        {"role": "assistant", "content": "working"}
    ]
    h = harness(repo, delivery, now)

    await h.run_once()
    assert delivery.get_session_messages.await_count == 1

    # The product-harness-v1 identity changes when state_entry_id or
    # human_activity_id changes, so a new epoch yields a new cooldown key.
    repo.probe = action("epoch-b", dispatched_at=NOW - timedelta(minutes=11))
    await h.run_once()

    assert delivery.get_session_messages.await_count == 2
    assert list(h._probe_cooldowns) == [(1, "epoch-b")]


@pytest.mark.asyncio
async def test_expired_cooldown_is_deleted_and_probe_resumes():
    now = [NOW]
    repo = FakeRepository(
        pages=[[1], [1]],
        probe=action("epoch-a", dispatched_at=NOW - timedelta(minutes=11)),
    )
    delivery = AsyncMock()
    delivery.get_session_messages.return_value = [
        {"role": "assistant", "content": "working"}
    ]
    h = harness(repo, delivery, now)

    await h.run_once()
    assert list(h._probe_cooldowns) == [(1, "epoch-a")]

    # Stage-runtime gate (dispatch + 20min) has passed; probe again. With no
    # message timestamp the new skip_until is already in the past, so the
    # expired entry is dropped instead of being re-recorded.
    now[0] = NOW + timedelta(minutes=10)
    await h.run_once()

    assert delivery.get_session_messages.await_count == 2
    assert h._probe_cooldowns == {}


@pytest.mark.asyncio
async def test_empty_history_keeps_immediate_claim_and_records_no_cooldown():
    repo = FakeRepository(
        pages=[[1]],
        probe=action("epoch-a", dispatched_at=NOW - timedelta(minutes=11)),
    )
    delivery = AsyncMock()
    delivery.get_session_messages.return_value = []
    h = harness(repo, delivery, [NOW])

    await h.run_once()

    assert delivery.get_session_messages.await_count == 1
    assert repo.claim_calls == 1
    assert h._probe_cooldowns == {}


def test_cooldown_capacity_is_bounded_below_one_megabyte():
    assert (
        _PROBE_COOLDOWN_CAPACITY * _PROBE_COOLDOWN_ENTRY_MAX_BYTES
        < _PROBE_COOLDOWN_BUDGET_BYTES
    )


def test_cooldown_budget_covers_a_measured_entry():
    sample_key = (1, "product-harness-v1:" + "a" * 64)
    sample_value = NOW
    measured_entry_bytes = (
        sys.getsizeof(sample_key)
        + sum(sys.getsizeof(part) for part in sample_key)
        + sys.getsizeof(sample_value)
        + 64  # one dict slot and container bookkeeping
    )
    assert (
        _PROBE_COOLDOWN_CAPACITY * measured_entry_bytes
        < _PROBE_COOLDOWN_BUDGET_BYTES
    )


def test_durable_action_payload_excludes_probe_only_dispatch_instant():
    payload = action_audit_payload(action("epoch-a", dispatched_at=NOW))
    assert set(payload) == {
        "action_id",
        "collet_id",
        "rollout_id",
        "stage_id",
        "kind",
        "stage_name",
        "route",
    }
    assert "state_entered_at" not in payload


def test_cooldown_key_tracks_the_intervention_epoch():
    def epoch_action(**changes):
        identity = {
            "scope": {"avernet_tenant": "tenant", "env": "test"},
            "collet_id": 1,
            "rollout_id": 2,
            "stage_id": 3,
            "state_entry_id": "dispatch:1",
            "human_activity_id": None,
            "kind": K.MISSING_WORK_INTERVENTION,
            **changes,
        }
        return action(intervention_id(**identity), dispatched_at=NOW)

    base = epoch_action()
    assert ColletHarness._probe_epoch_key(base) == (1, base.action_id)
    assert (
        ColletHarness._probe_epoch_key(epoch_action(state_entry_id="dispatch:2"))
        != ColletHarness._probe_epoch_key(base)
    )
    assert (
        ColletHarness._probe_epoch_key(epoch_action(human_activity_id="human:1"))
        != ColletHarness._probe_epoch_key(base)
    )


def test_cooldown_table_prunes_expired_and_evicts_oldest_at_capacity():
    now = [NOW]
    h = harness(FakeRepository(pages=[[1]]), AsyncMock(), now)
    h._probe_cooldowns[(99, "expired")] = NOW - timedelta(seconds=1)
    h._prune_probe_cooldowns(NOW)
    assert h._probe_cooldowns == {}

    for index in range(_PROBE_COOLDOWN_CAPACITY):
        h._probe_cooldowns[(1000 + index, f"key-{index}")] = NOW + timedelta(
            minutes=index
        )
    probe = action("fresh", dispatched_at=NOW - timedelta(minutes=11))
    h._defer_next_probe(probe, WorkHistory(has_messages=True), NOW)

    assert len(h._probe_cooldowns) == _PROBE_COOLDOWN_CAPACITY
    assert (1000, "key-0") not in h._probe_cooldowns
    assert (1, "fresh") in h._probe_cooldowns


@pytest.mark.asyncio
async def test_keyset_pagination_wrap_clears_the_cooldown_table():
    full_page = list(range(1, 51))
    repo = FakeRepository(pages=[full_page, [1]], probe=None)
    h = harness(repo, AsyncMock(), [NOW])

    await h.run_once()
    h._probe_cooldowns[(1, "epoch-a")] = NOW + timedelta(minutes=5)

    await h.run_once()

    assert h._probe_cooldowns == {}


@pytest.mark.asyncio
async def test_small_population_does_not_clear_cooldowns_between_ticks():
    repo = FakeRepository(pages=[[1], [1]], probe=None)
    h = harness(repo, AsyncMock(), [NOW])

    await h.run_once()
    h._probe_cooldowns[(1, "epoch-a")] = NOW + timedelta(minutes=5)
    await h.run_once()

    assert h._probe_cooldowns == {(1, "epoch-a"): NOW + timedelta(minutes=5)}
