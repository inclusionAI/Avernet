"""Deterministic probe cooldown for nonempty, fresh RUNNING-session history."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
    _ProbeDeferrals,
)
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_activity,
    age_state,
    audit,
)


def messages_aged(age):
    return [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - age).isoformat(),
        }
    ]


@pytest.mark.asyncio
async def test_fresh_nonempty_history_skips_repeated_remote_probes(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))

    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1
    # The second tick lands inside skip_until, so no remote read is issued.
    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_probe_resumes_at_skip_until_and_fires_stale_work(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))
    now = [NOW]
    harness = ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: now[0],
    )

    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    # skip_until = max(NOW-1min+10min, NOW-21min+20min) = NOW+9min.
    now[0] = NOW + timedelta(minutes=9, seconds=1)
    assert (await harness.run_once())["sent"] == 1
    assert h.bot.get_session_messages.await_count == 2
    claim = audit(h, "product_runtime.harness.claimed")[0][1]
    assert K.STALE_WORK_INTERVENTION.value in claim


@pytest.mark.asyncio
async def test_new_human_epoch_reopens_the_probe_immediately(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))

    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "fresh-human", "progress?")
        assert (
            h.adapter.get_collet(h.collet.id).current().rollout_id
            == h.rollout.rollout_id
        )
    age_activity(h, timedelta(seconds=1))

    # A new human epoch changes the deterministic action id, so the old
    # cooldown row no longer applies and the next tick probes again.
    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 2


def test_probe_deferrals_expire_and_bound_capacity():
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    table = _ProbeDeferrals(capacity=2)

    table.defer("a", now + timedelta(minutes=1), now)
    table.defer("b", now + timedelta(minutes=5), now)
    assert table.deferred("a", now) is True
    assert len(table) == 2

    # Capacity evicts the row closest to expiry, keeping the table bounded.
    table.defer("c", now + timedelta(minutes=10), now)
    assert len(table) == 2
    assert table.deferred("a", now) is False

    # Expired rows are dropped on read, not retained forever.
    assert table.deferred("b", now + timedelta(minutes=6)) is False
    assert len(table) == 1


def test_probe_deferrals_can_be_cleared_at_a_pagination_wrap():
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    table = _ProbeDeferrals()
    table.defer("a", now + timedelta(minutes=5), now)
    assert len(table) == 1
    table.clear()
    assert len(table) == 0


@pytest.mark.asyncio
async def test_pagination_wrap_clears_probe_deferrals(supervised, monkeypatch):
    h = supervised
    monkeypatch.setattr(h.store, "scan", lambda *_args, **_kwargs: [])
    await h.harness.run_once()  # establishes the per-scope page state
    scope = next(iter(h.harness._page_full))
    h.harness._probe_deferrals.defer("seed", NOW + timedelta(minutes=5), NOW)
    h.harness._page_full[scope] = True

    await h.harness.run_once()

    assert len(h.harness._probe_deferrals) == 0
