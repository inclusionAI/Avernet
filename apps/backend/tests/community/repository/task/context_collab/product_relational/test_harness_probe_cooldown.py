"""Real SQL/consumer coverage for the nonempty fresh-history probe cooldown.

The remote session history is only re-read once the newest message *and* the
Stage dispatch clocks can actually make the stale-work rule fire. Inside that
deterministic window the harness skips the remote read, while the ordinary SQL
idle rules keep running every tick.
"""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    _PROBE_SKIP_MAX_ENTRIES,
    ColletHarness,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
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


def harness_at(h, clock):
    return ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=clock,
    )


def scope():
    return (get_current_avernet_tenant(), get_current_env())


async def probe(h, harness):
    with actor_context_scope(HARNESS_ACTOR):
        return await harness._next_action(h.collet.id, scope())


@pytest.mark.asyncio
async def test_fresh_nonempty_history_is_deferred_until_skip_until(supervised, caplog):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))
    now = [NOW]
    harness = harness_at(h, lambda: now[0])
    caplog.set_level("INFO")

    # First probe: newest message + 10m == dispatch + 20m == NOW + 9m.
    assert await probe(h, harness) is None
    assert h.bot.get_session_messages.await_count == 1
    assert len(harness._probe_skip_until) == 1
    checked = [r for r in caplog.records if "harness.history_checked" in r.getMessage()]
    assert len(checked) == 1
    caplog.clear()

    # Inside the window: no remote read, no history_checked log.
    now[0] = NOW + timedelta(minutes=8)
    assert await probe(h, harness) is None
    assert h.bot.get_session_messages.await_count == 1
    assert not [
        r for r in caplog.records if "harness.history_checked" in r.getMessage()
    ]
    assert [
        r for r in caplog.records if "harness.history_deferred" in r.getMessage()
    ]

    # At the boundary a probe runs again but the strict staleness gate still
    # holds (message exactly 10 minutes old), so detection is not lost.
    now[0] = NOW + timedelta(minutes=9)
    assert await probe(h, harness) is None
    assert h.bot.get_session_messages.await_count == 2

    # One minute later both strict gates pass: stale work fires exactly then.
    now[0] = NOW + timedelta(minutes=10)
    action = await probe(h, harness)
    assert action is not None
    assert action.kind is K.STALE_WORK_INTERVENTION
    assert h.bot.get_session_messages.await_count == 3


@pytest.mark.asyncio
async def test_new_human_epoch_invalidates_the_probe_window(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))
    harness = harness_at(h, lambda: NOW)

    assert await probe(h, harness) is None
    assert h.bot.get_session_messages.await_count == 1
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human-epoch", "hello")

    # The human message opens a new identity epoch, so the old window no longer
    # applies and the next tick probes again immediately.
    assert await probe(h, harness) is None
    assert h.bot.get_session_messages.await_count == 2


@pytest.mark.asyncio
async def test_future_message_timestamp_is_clamped_to_a_bounded_window(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=-60))
    harness = harness_at(h, lambda: NOW)

    assert await probe(h, harness) is None

    [until] = harness._probe_skip_until.values()
    assert until == NOW + timedelta(minutes=20)


@pytest.mark.asyncio
async def test_single_page_fleet_keeps_probe_window_across_ticks(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))
    now = [NOW]
    harness = harness_at(h, lambda: now[0])

    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1
    assert len(harness._probe_skip_until) == 1

    # A fleet that fits in one page keeps cursor 0, so the window survives the
    # next tick instead of being cleared with a false "wrap".
    now[0] = NOW + timedelta(minutes=1)
    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1


@pytest.mark.asyncio
async def test_genuine_pagination_wrap_clears_probe_window(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    harness = harness_at(h, lambda: NOW)
    tenant_env = scope()
    harness._after_ids[tenant_env] = 10_000
    harness._probe_skip_until[(tenant_env, "product-harness-v1:" + "0" * 64)] = (
        NOW + timedelta(minutes=10)
    )

    # A non-zero cursor followed by a short page is a real keyset wrap.
    assert (await harness.run_once())["scanned"] == 0
    assert harness._probe_skip_until == {}


def test_probe_window_table_has_a_hard_capacity_cap(supervised):
    h = supervised
    harness = harness_at(h, lambda: NOW)
    for index in range(_PROBE_SKIP_MAX_ENTRIES + 250):
        harness._probe_skip_until[(scope(), f"key-{index}")] = NOW + timedelta(
            minutes=10
        )

    harness._prune_probe_skips(NOW)

    assert len(harness._probe_skip_until) == _PROBE_SKIP_MAX_ENTRIES
    # 1024 short keys + aware instants stay far below the 1 MB budget.
    assert _PROBE_SKIP_MAX_ENTRIES * 512 < 1024 * 1024


@pytest.mark.asyncio
async def test_probe_window_still_evaluates_ordinary_idle_rules(supervised, monkeypatch):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))
    harness = harness_at(h, lambda: NOW)

    assert await probe(h, harness) is None
    calls = []
    real_claim = h.store.claim

    def spying_claim(collet_id, now, **kwargs):
        calls.append(kwargs)
        return real_claim(collet_id, now, **kwargs)

    monkeypatch.setattr(h.store, "claim", spying_claim)
    assert await probe(h, harness) is None

    # A deferred Collet still goes through the ordinary SQL claim, without the
    # history candidate (expected=...) that only missing-work uses.
    assert calls == [{}]


@pytest.mark.asyncio
async def test_claim_payload_does_not_persist_the_transient_dispatch_instant(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    assert (await h.harness.run_once())["sent"] == 1

    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert "dispatched_at" not in claim["action"]
