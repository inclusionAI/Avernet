"""Real SQL/DI coverage for the stale nonempty-session retry rule.

A RUNNING Stage whose session history exists but whose newest message is over
ten minutes old (and that has itself run for over twenty minutes) must request a
whole-task retry through the existing Product ``interactive`` authority.
"""

import json
import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    MESSAGES,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_harness import (
    SqlColletHarnessRepository,
)
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_state,
    audit,
    set_status,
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
async def test_stale_work_intervenes_through_interactive(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    result = await h.harness.run_once()

    assert result == {"scanned": 1, "sent": 1, "skipped": 0, "errors": 0}
    args, actor = h.calls[0]
    assert args[0] == h.rollout.rollout_id
    assert args[2] == MESSAGES[K.STALE_WORK_INTERVENTION]
    assert actor == HARNESS_ACTOR
    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.STALE_WORK_INTERVENTION.value
    # The stale retry uses the interactive authority; the planner may message a
    # planner bot, but the harness must not send a progress question to the worker.
    assert all(
        sent.kwargs["metadata"].get("product_capability") == "stage-improvement-agent@1"
        for sent in h.bot.send_message.await_args_list
    )


@pytest.mark.asyncio
async def test_recent_message_is_neither_stale_nor_missing(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=9))

    assert (await h.harness.run_once())["sent"] == 0

    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recent_index",
    [0, 99, 199, None],
    ids=["newest-first", "newest-middle", "newest-last", "all-stale"],
)
async def test_history_window_uses_newest_timestamp_not_prefix_or_order(
    supervised, recent_index
):
    h = supervised
    age_state(h, timedelta(minutes=21))
    history = [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - timedelta(minutes=15)).isoformat(),
        }
        for _ in range(200)
    ]
    if recent_index is not None:
        history[recent_index] = messages_aged(timedelta(minutes=1))[0]

    async def read_history(_session_id, *, limit, **_kwargs):
        # BaaS applies the caller's limit to the provider's history prefix.
        return history[:limit]

    h.bot.get_session_messages.side_effect = read_history

    stale = recent_index is None
    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": int(stale),
        "skipped": int(not stale),
        "errors": 0,
    }
    if stale:
        h.interactive.assert_awaited_once()
        claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
        assert claim["action"]["kind"] == K.STALE_WORK_INTERVENTION.value
    else:
        h.interactive.assert_not_awaited()
        assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_stage_running_under_twenty_minutes_is_not_stale(supervised):
    h = supervised
    age_state(h, timedelta(minutes=19))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    assert (await h.harness.run_once())["sent"] == 0

    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run_seconds", "message_seconds", "stale"),
    [
        (1199, 601, False),
        (1200, 601, False),
        (1201, 599, False),
        (1201, 600, False),
        (1201, 601, True),
    ],
)
async def test_stale_work_requires_both_strict_thresholds(
    supervised, run_seconds, message_seconds, stale
):
    h = supervised
    age_state(h, timedelta(seconds=run_seconds))
    h.bot.get_session_messages.return_value = messages_aged(
        timedelta(seconds=message_seconds)
    )

    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": int(stale),
        "skipped": int(not stale),
        "errors": 0,
    }
    if stale:
        h.interactive.assert_awaited_once()
        claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
        assert claim["action"]["kind"] == K.STALE_WORK_INTERVENTION.value
    else:
        h.interactive.assert_not_awaited()
        assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_empty_history_still_uses_missing_work(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = []

    assert (await h.harness.run_once())["sent"] == 1

    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.MISSING_WORK_INTERVENTION.value
    assert h.interactive.await_args.args[2].startswith("经检测")


@pytest.mark.asyncio
async def test_undated_message_does_not_trigger_stale_or_missing(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = [
        {"role": "assistant", "content": "working"}
    ]

    assert (await h.harness.run_once())["sent"] == 0

    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_stale_work_is_not_resent_on_the_next_tick(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    assert (await h.harness.run_once())["sent"] == 1
    assert (await h.harness.run_once())["sent"] == 0

    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1


@pytest.mark.asyncio
async def test_stale_work_is_fenced_when_a_human_epoch_arrives_during_read(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=21))

    async def read_history(*args, **kwargs):
        with actor_context_scope(h.owner):
            await h.products.interactive(h.rollout.rollout_id, "fresh", "progress?")
        return messages_aged(timedelta(minutes=11))

    h.bot.get_session_messages.side_effect = read_history

    assert (await h.harness.run_once())["sent"] == 0

    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["RUN_FINISHED", "REVIEWING", "RUN_FAILED"])
async def test_settled_or_reviewing_stage_never_triggers_stale(supervised, status):
    from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
        StatusEnum as S,
    )

    h = supervised
    age_state(h, timedelta(minutes=21))
    set_status(h, getattr(S, status))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    assert (await h.harness.run_once())["sent"] == 0

    h.bot.get_session_messages.assert_not_awaited()
    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_stale_claim_rechecks_scheduler_owner_after_history_read(supervised):
    """Losing the scheduler lease during the remote read must fence the claim."""
    h = supervised
    age_state(h, timedelta(minutes=21))
    allowed = [True]
    h.store.can_claim = lambda session: allowed[0]

    async def read_history(*args, **kwargs):
        # A handover happens while the remote read holds no SQL transaction.
        allowed[0] = False
        return messages_aged(timedelta(minutes=11))

    h.bot.get_session_messages.side_effect = read_history

    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }
    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_stale_claim_reserves_only_after_owner_recheck(supervised):
    """Owner unchanged: the stale reservation still reads ownership in-transaction."""
    h = supervised
    age_state(h, timedelta(minutes=21))
    checks = []

    def can_claim(session):
        checks.append(session)
        return True

    h.store.can_claim = can_claim
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    assert (await h.harness.run_once())["sent"] == 1
    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.STALE_WORK_INTERVENTION.value
    assert checks  # ownership is re-read even when it has not changed


@pytest.mark.asyncio
async def test_ownership_switch_after_claim_keeps_existing_settlement(supervised):
    """A committed reservation settles under its original rules after a handover."""
    h = supervised
    age_state(h, timedelta(minutes=21))
    allowed = [True]
    h.store.can_claim = lambda session: allowed[0]

    with actor_context_scope(HARNESS_ACTOR):
        probe = h.store.history_candidate(h.collet.id, NOW)
        action = h.store.claim_stale(
            h.collet.id,
            NOW,
            expected=probe,
            last_message_at=NOW - timedelta(minutes=11),
        )
    assert action is not None
    assert action.kind is K.STALE_WORK_INTERVENTION

    allowed[0] = False  # handover after the reservation committed
    with actor_context_scope(HARNESS_ACTOR):
        h.store.finish(action, "sent", "run-1")
    assert '"outcome":"sent"' in audit(h, "product_runtime.harness.result")[0][1]


@pytest.mark.asyncio
async def test_concurrent_stale_replicas_claim_once_with_owner_check(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=11))

    def owner(session):
        return True

    h.store.can_claim = owner
    replica_repo = SqlColletHarnessRepository(h.repo)
    replica_repo.can_claim = owner
    replica = ColletHarness(
        replica_repo,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: NOW,
    )

    results = await asyncio.gather(h.harness.run_once(), replica.run_once())

    assert sum(result["sent"] for result in results) == 1
    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1
    assert (await replica.run_once())["sent"] == 0
