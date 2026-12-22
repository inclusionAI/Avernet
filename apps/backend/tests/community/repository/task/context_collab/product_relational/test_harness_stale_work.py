"""SQL/consumer coverage for the one-hour stale-message recovery rule."""

import json
from datetime import timedelta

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
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_activity,
    age_state,
    audit,
)


STALE_MESSAGE = "检测发现任务执行异常，请整体重试RE_DO"


def expected_missing_work(name="z_design"):
    return (
        f"经检测，当前任务的stage：{name}长时间处于RUNNING状态，"
        "但是检测不到实际工作消息，判定为任务异常，总体需要重试，请RE_DO"
    )


def message(age):
    return {
        "role": "assistant",
        "content": "working",
        "created_at": (NOW - age).isoformat(),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runtime_seconds", "message_age", "intervene"),
    [
        (3599, timedelta(minutes=31), False),
        (3600, timedelta(minutes=31), False),
        (3601, timedelta(minutes=30), False),
        (3601, timedelta(minutes=1), False),
        (3601, timedelta(minutes=30, seconds=1), True),
    ],
)
async def test_stale_work_needs_strict_runtime_and_message_age(
    supervised, runtime_seconds, message_age, intervene
):
    h = supervised
    age_state(h, timedelta(seconds=runtime_seconds))
    h.bot.get_session_messages.return_value = [message(message_age)]
    result = await h.harness.run_once()
    assert result["sent"] == int(intervene)
    assert h.interactive.await_count == int(intervene)
    if intervene:
        assert h.interactive.await_args.args[2] == STALE_MESSAGE


@pytest.mark.asyncio
async def test_stale_work_uses_interactive_and_reserves_its_own_kind(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    h.bot.get_session_messages.return_value = [message(timedelta(minutes=31))]
    assert (await h.harness.run_once())["sent"] == 1
    args, actor = h.calls[0]
    assert args[0] == h.rollout.rollout_id
    assert args[2] == STALE_MESSAGE
    assert actor == HARNESS_ACTOR
    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.STALE_WORK_INTERVENTION.value
    assert claim["action"]["stage_name"] == "z_design"
    assert args[1] == claim["action"]["action_id"]
    assert not audit(h, "product_runtime.interaction.received")


@pytest.mark.asyncio
async def test_stale_work_takes_priority_over_ordinary_idle_intervention(supervised):
    h = supervised
    age_state(h, timedelta(hours=7))
    h.bot.get_session_messages.return_value = [message(timedelta(minutes=45))]
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == STALE_MESSAGE
    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.STALE_WORK_INTERVENTION.value


@pytest.mark.asyncio
async def test_empty_history_after_one_hour_keeps_the_missing_work_message(
    supervised,
):
    h = supervised
    age_state(h, timedelta(hours=2))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == expected_missing_work()
    claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
    assert claim["action"]["kind"] == K.MISSING_WORK_INTERVENTION.value


@pytest.mark.asyncio
async def test_newest_message_wins_even_when_the_api_returns_unordered_records(
    supervised,
):
    h = supervised
    age_state(h, timedelta(hours=2))
    h.bot.get_session_messages.return_value = [
        message(timedelta(minutes=45)),
        message(timedelta(minutes=5)),
    ]
    assert (await h.harness.run_once())["sent"] == 0
    h.interactive.assert_not_awaited()


@pytest.mark.asyncio
async def test_fresh_history_falls_through_to_ordinary_idle_action(supervised):
    h = supervised
    age_state(h, timedelta(hours=3))
    h.bot.get_session_messages.return_value = [message(timedelta(minutes=5))]
    assert (await h.harness.run_once())["sent"] == 1
    h.interactive.assert_not_awaited()
    assert h.bot.send_message.await_args.kwargs["message"] == (
        "任务已运行较长时间，请汇报当前任务进度、已完成内容、阻塞问题以及预计完成时间。"
    )


@pytest.mark.asyncio
async def test_stale_work_is_reserved_once_per_execution_epoch(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    h.bot.get_session_messages.return_value = [message(timedelta(minutes=31))]
    assert (await h.harness.run_once())["sent"] == 1
    assert (await h.harness.run_once())["sent"] == 0
    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1


@pytest.mark.asyncio
async def test_human_input_does_not_reset_stale_work_dispatch_age(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human-check", "progress?")
        assert (
            h.adapter.get_collet(h.collet.id).current().rollout_id
            == h.rollout.rollout_id
        )
    age_activity(h, timedelta(minutes=1), timedelta(minutes=1))
    h.bot.get_session_messages.return_value = [message(timedelta(minutes=31))]
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == STALE_MESSAGE
