"""Real SQL/DI coverage for the stale nonempty-session retry rule.

A RUNNING Stage whose session history exists but whose newest message is over
ten minutes old (and that has itself run for over twenty minutes) must request a
whole-task retry through the existing Product ``interactive`` authority.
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
    MESSAGES,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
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
async def test_fresh_nonempty_history_cools_down_until_the_stale_gate(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    now = [NOW]
    harness = ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: now[0],
    )
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))

    assert (await harness.run_once())["sent"] == 0
    now[0] += timedelta(minutes=5)
    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    # skip_until = max(message + 10min, dispatch + 20min) = NOW + 9min. At
    # NOW + 10min the message is 11 minutes old and the Stage has run 21
    # minutes, so the first tick after the cooldown triggers stale work.
    now[0] += timedelta(minutes=5)
    assert (await harness.run_once())["sent"] == 1
    assert h.bot.get_session_messages.await_count == 2
    assert h.interactive.await_args.args[2] == MESSAGES[K.STALE_WORK_INTERVENTION]


@pytest.mark.asyncio
async def test_new_human_message_resumes_probing_inside_the_cooldown(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    now = [NOW]
    harness = ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: now[0],
    )
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))

    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human", "still there?")

    # A new human message changes human_activity_id, hence the
    # product-harness-v1 identity and the cooldown key.
    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 2


@pytest.mark.asyncio
async def test_ordinary_idle_clock_still_fires_inside_the_cooldown(supervised):
    h = supervised
    age_state(h, timedelta(minutes=119))
    now = [NOW]
    harness = ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: now[0],
    )
    h.bot.get_session_messages.return_value = messages_aged(timedelta(minutes=1))

    assert (await harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 1

    now[0] += timedelta(minutes=2)
    assert (await harness.run_once())["sent"] == 1
    assert h.bot.get_session_messages.await_count == 1
    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.ASK_PROGRESS.value
