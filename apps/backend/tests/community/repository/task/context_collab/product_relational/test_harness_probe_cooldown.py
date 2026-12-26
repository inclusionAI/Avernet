"""Deterministic nonempty-history probe cooldown (no repeated remote reads)."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    MESSAGES,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    _MAX_PROBE_COOLDOWNS,
    ColletHarness,
)
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_state,
    audit,
)


def fresh_message(age=timedelta(minutes=1)):
    return [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - age).isoformat(),
        }
    ]


@pytest.mark.asyncio
async def test_cooldown_skips_remote_read_then_resumes_at_the_stale_work_edge(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = fresh_message()
    now = [NOW]
    harness = ColletHarness(
        h.store, SimpleNamespace(interactive=h.interactive), h.bot, clock=lambda: now[0]
    )

    # First tick reads once and records skip_until = max(msg + 10, dispatch + 20)
    # = NOW + 9 minutes (dispatch is NOW - 11, message is NOW - 1).
    assert await harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }
    assert h.bot.get_session_messages.await_count == 1

    # Repeated ticks inside the window must not touch the provider at all.
    now[0] = NOW + timedelta(minutes=5)
    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    # At the first instant stale-work can fire the deferred read resumes and the
    # existing rule still engages: no detection sensitivity is lost.
    now[0] = NOW + timedelta(minutes=10)
    assert (await harness.run_once())["sent"] == 1
    assert h.bot.get_session_messages.await_count == 2
    assert h.interactive.await_args.args[2] == MESSAGES[K.STALE_WORK_INTERVENTION]
    claim = audit(h, "product_runtime.harness.claimed")
    assert len(claim) == 1


@pytest.mark.asyncio
async def test_new_human_epoch_invalidates_the_cooldown_immediately(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = [
        {"role": "assistant", "content": "working"}
    ]
    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1
    # The undated nonempty history defers to dispatch + 20 minutes, so a second
    # identical tick would normally be suppressed.
    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    # A brand-new human message is a new human_activity epoch: the identity key
    # changes and the next tick must probe again instead of reusing skip_until.
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human-2", "checking")
    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 2


@pytest.mark.asyncio
async def test_cooldown_table_is_bounded_and_prunes_expired_entries(supervised):
    h = supervised
    harness = ColletHarness(
        h.store, SimpleNamespace(interactive=h.interactive), h.bot, clock=lambda: NOW
    )
    for index in range(_MAX_PROBE_COOLDOWNS + 25):
        harness._defer_probe((index,), NOW + timedelta(minutes=5), NOW)
    assert len(harness._probe_cooldowns) == _MAX_PROBE_COOLDOWNS

    harness._prune_probe_cooldowns(NOW + timedelta(minutes=6))
    assert not harness._probe_cooldowns


@pytest.mark.asyncio
async def test_cooldown_key_is_the_intervention_identity_epoch(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = [
        {"role": "assistant", "content": "working"}
    ]
    assert (await h.harness.run_once())["sent"] == 0
    assert len(h.harness._probe_cooldowns) == 1
    (key,) = h.harness._probe_cooldowns
    # Scope + collet/rollout/stage + the frozen product-harness-v1 identity,
    # which itself encodes state_entry, human_activity and the probe action.
    assert (key[2], key[3]) == (h.collet.id, h.rollout.rollout_id)
    assert key[4] == h.rollout.stages[0].stage_rollout_id
    assert key[-1].startswith("product-harness-v1:")
