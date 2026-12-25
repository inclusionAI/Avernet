"""Real SQL/DI coverage for the no-receipt, missing-session-work recovery rule."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness import (
    service as harness_service,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    HarnessClaimStatus,
    WorkHistory,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HarnessActionKind as K,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_harness import (
    SqlColletHarnessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    EventRow,
)
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_activity,
    age_creation,
    age_state,
    audit,
    set_status,
)


@pytest.fixture(autouse=True)
def no_query_backoff(monkeypatch):
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 0)


def expected_message(name="z_design"):
    return (
        f"经检测，当前任务的stage：{name}长时间处于RUNNING状态，"
        "但是检测不到实际工作消息，判定为任务异常，总体需要重试，请RE_DO"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [599, 600, 601])
async def test_dispatch_age_is_strictly_over_ten_minutes(supervised, seconds):
    h = supervised
    age_state(h, timedelta(seconds=seconds))
    h.bot.get_session_messages.return_value = []
    due = seconds > 600
    assert await h.harness.run_once() == {
        "scanned": 1,
        "sent": int(due),
        "skipped": int(not due),
        "errors": 0,
    }
    assert h.bot.get_session_messages.await_count == int(due)
    assert h.interactive.await_count == int(due)
    if due:
        args, actor = h.calls[0]
        assert args[0] == h.rollout.rollout_id
        assert args[2] == expected_message()
        assert actor == HARNESS_ACTOR
        claim = json.loads(audit(h, "product_runtime.harness.claimed")[0][1])
        assert args[1] == claim["action"]["action_id"]
        assert claim["action"]["kind"] == K.MISSING_WORK_INTERVENTION.value
        assert claim["action"]["stage_name"] == "z_design"
        assert not audit(h, "product_runtime.interaction.received")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcomes", "queries", "intervene"),
    [
        ([[]], 1, True),
        ([[{"role": "user", "content": "task"}]], 1, False),
        ([TimeoutError("private") for _ in range(4)], 4, True),
        ([TimeoutError("private"), []], 2, True),
        ([TimeoutError("private")] * 3 + [[{"role": "assistant"}]], 4, False),
    ],
)
async def test_history_failure_retries_three_times_but_empty_is_final(
    supervised, outcomes, queries, intervene, caplog
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.side_effect = outcomes
    result = await h.harness.run_once()
    assert result["sent"] == int(intervene)
    assert result["errors"] == 0
    assert h.bot.get_session_messages.await_count == queries
    assert h.interactive.await_count == int(intervene)
    assert "private" not in caplog.text
    if intervene:
        assert h.interactive.await_args.args[2] == expected_message()
        outcome = json.loads(audit(h, "product_runtime.harness.result")[0][1])
        assert outcome["outcome"] == "sent"


@pytest.mark.asyncio
async def test_existing_messages_are_rechecked_without_consuming_a_claim(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    assert (await h.harness.run_once())["sent"] == 0
    assert (await h.harness.run_once())["sent"] == 0
    assert h.bot.get_session_messages.await_count == 2
    assert not audit(h, "product_runtime.harness.claimed")
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == expected_message()


@pytest.mark.asyncio
async def test_history_uses_persisted_stage_route_not_future_stage_or_current_owner(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    with h.db.orm_session() as session:
        row = (
            session.query(EventRow)
            .filter_by(event_kind="product_runtime.stage.dispatched")
            .one()
        )
        payload = json.loads(row.payload)
        payload["route"]["owner_id"] = "actual-worker-owner"
        row.payload = json.dumps(payload)
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    h.bot.get_session_messages.assert_awaited_once_with(
        h.rollout.stages[0].session_id,
        limit=1000,
        bot_id="worker:actual-worker-owner",
        lifecycle_stage="online",
    )
    assert h.interactive.await_args.args[2] == expected_message("z_design")
    assert h.rollout.stages[-1].status is S.CREATE


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [7201, 21601])
async def test_missing_work_takes_priority_over_ordinary_idle_intervention(
    supervised, seconds
):
    h = supervised
    age_state(h, timedelta(seconds=seconds))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_count == 1
    assert h.interactive.await_args.args[2] == expected_message()
    assert all(
        sent.kwargs["metadata"].get("product_capability") == "stage-improvement-agent@1"
        for sent in h.bot.send_message.await_args_list
    )  # No progress question or direct worker redispatch.


@pytest.mark.asyncio
async def test_human_input_does_not_reset_dispatch_age(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human", "progress?")
    age_activity(h, timedelta(minutes=1), timedelta(minutes=1))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == expected_message()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["finished", "human", "successor", "aged_out"])
async def test_history_result_is_fenced_when_state_changes_during_query(
    supervised, change
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    now = [NOW]
    if change == "aged_out":
        age_creation(h, timedelta(hours=12) - timedelta(seconds=1))
    harness = ColletHarness(
        h.store, SimpleNamespace(interactive=h.interactive), h.bot, clock=lambda: now[0]
    )

    async def read_history(*args, **kwargs):
        if change == "finished":
            set_status(h, S.RUN_FINISHED)
        elif change == "aged_out":
            now[0] += timedelta(seconds=2)
        else:
            if change == "successor":
                proposal = json.loads(h.bot.get_run.return_value["result"]["content"])
                proposal.update(action="RE_DO", adjustment="retry task")
                proposal["stages"][0].update(action="RE_DO", adjustment="retry")
                h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
            with actor_context_scope(h.owner):
                await h.products.interactive(
                    h.rollout.rollout_id, "concurrent", "retry or check"
                )
        return []

    h.bot.get_session_messages.side_effect = read_history
    assert await harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }
    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_parallel_ticks_and_restart_do_not_duplicate_missing_work_intervention(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    replica = ColletHarness(
        SqlColletHarnessRepository(h.repo),
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: NOW,
    )
    results = await asyncio.gather(h.harness.run_once(), replica.run_once())
    assert sum(result["sent"] for result in results) == 1
    assert sum(result["errors"] for result in results) == 0
    assert h.interactive.await_count == 1
    queries = h.bot.get_session_messages.await_count
    assert (await replica.run_once())["sent"] == 0
    # A claimed action stays observable: the restart still inspects history so a
    # later stale-work signal can be noticed, but it never resends the claim.
    assert h.bot.get_session_messages.await_count == queries + 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1
    assert len(audit(h, "product_runtime.harness.result")) == 1


@pytest.mark.asyncio
async def test_failed_intervention_is_unknown_and_is_not_automatically_resent(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    h.interactive.side_effect = TimeoutError("private")
    assert (await h.harness.run_once())["errors"] == 1
    result = audit(h, "product_runtime.harness.result")[0][1]
    assert json.loads(result)["outcome"] == "unknown"
    assert "private" not in result
    assert (await h.harness.run_once())["sent"] == 0
    assert h.interactive.await_count == 1


@pytest.mark.asyncio
async def test_cancelled_history_read_is_not_retried_or_converted_into_redo(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await h.harness.run_once()
    assert h.bot.get_session_messages.await_count == 1
    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.claimed")


@pytest.mark.asyncio
async def test_intervention_uses_existing_governed_redo_path(supervised):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    proposal = json.loads(h.bot.get_run.return_value["result"]["content"])
    proposal.update(action="RE_DO", adjustment="retry task")
    proposal["stages"][0].update(action="RE_DO", adjustment="retry")
    h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_args.args[2] == expected_message()
    with actor_context_scope(h.owner):
        successor = h.adapter.get_collet(h.collet.id).current()
    assert successor.rollout_id != h.rollout.rollout_id
    assert successor.stages[0].stage_rollout_id != h.rollout.stages[0].stage_rollout_id


@pytest.mark.asyncio
async def test_crashed_missing_work_claim_keeps_observing_but_is_not_reissued(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    with actor_context_scope(HARNESS_ACTOR):
        observation = h.store.observe(h.collet.id, NOW)
        assert observation is not None
        claimed = h.store.claim_history(
            h.collet.id,
            NOW,
            expected=observation,
            history=WorkHistory(False, None),
        )
        assert claimed.status is HarnessClaimStatus.CLAIMED
    assert (await h.harness.run_once())["sent"] == 0
    # The unresolved claim is never reissued, yet observation continues.
    h.bot.get_session_messages.assert_awaited_once()
    h.interactive.assert_not_awaited()
    assert not audit(h, "product_runtime.harness.result")


@pytest.mark.asyncio
async def test_claimed_missing_work_keeps_observing_stale_evidence(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1

    # The planner returned DO_NOTHING. Later the same execution shows a
    # nonempty-but-stale session; observation must still find it and the
    # independent stale-work rule must be evaluated.
    h.bot.get_session_messages.return_value = [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - timedelta(minutes=11)).isoformat(),
        }
    ]
    assert (await h.harness.run_once())["sent"] == 1

    kinds = [
        json.loads(payload)["action"]["kind"]
        for _event_id, payload, _gmt in audit(h, "product_runtime.harness.claimed")
    ]
    assert kinds == [
        K.MISSING_WORK_INTERVENTION.value,
        K.STALE_WORK_INTERVENTION.value,
    ]
    assert h.bot.get_session_messages.await_count == 2
    assert h.interactive.await_count == 2


@pytest.mark.asyncio
async def test_missing_work_claim_does_not_block_two_hour_or_six_hour_rules(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1

    # A claimed missing-work action must not swallow the ordinary two-hour
    # progress question for the same still-running execution.
    age_state(h, timedelta(hours=3))
    h.bot.send_message.reset_mock()
    assert (await h.harness.run_once())["sent"] == 1
    worker_messages = [
        call.kwargs["message"]
        for call in h.bot.send_message.await_args_list
        if call.kwargs.get("metadata", {}).get("product_capability")
        == "context-collab-harness@1"
    ]
    assert worker_messages == [
        "任务已运行较长时间，请汇报当前任务进度、已完成内容、阻塞问题以及预计完成时间。"
    ]

    # The six-hour escalation remains independently eligible as well.
    age_state(h, timedelta(hours=7))
    assert (await h.harness.run_once())["sent"] == 1
    assert h.interactive.await_count == 2
    assert h.calls[-1][0][2] == "任务为什么运行这么久还不结束"


@pytest.mark.asyncio
async def test_unknown_missing_work_blocks_stale_retry_by_changing_kind(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = []
    h.interactive.side_effect = TimeoutError("private")
    assert (await h.harness.run_once())["errors"] == 1

    h.bot.get_session_messages.return_value = [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - timedelta(minutes=11)).isoformat(),
        }
    ]
    h.bot.get_session_messages.reset_mock()
    result = await h.harness.run_once()
    assert result["sent"] == 0
    assert result["errors"] == 0
    assert h.bot.get_session_messages.await_count == 1
    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1


@pytest.mark.asyncio
async def test_unknown_stale_work_blocks_missing_work_retry(supervised):
    h = supervised
    age_state(h, timedelta(minutes=21))
    h.bot.get_session_messages.return_value = [
        {
            "role": "assistant",
            "content": "working",
            "created_at": (NOW - timedelta(minutes=11)).isoformat(),
        }
    ]
    h.interactive.side_effect = TimeoutError("private")
    assert (await h.harness.run_once())["errors"] == 1

    h.bot.get_session_messages.return_value = []
    h.bot.get_session_messages.reset_mock()
    result = await h.harness.run_once()
    assert result["sent"] == 0
    assert result["errors"] == 0
    assert h.bot.get_session_messages.await_count == 1
    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1


@pytest.mark.asyncio
async def test_human_epoch_change_during_history_read_discards_observation(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    # First tick claims missing work; the human epoch now exists in the claim.
    assert (await h.harness.run_once())["sent"] == 1

    harness = ColletHarness(
        h.store,
        SimpleNamespace(interactive=h.interactive),
        h.bot,
        clock=lambda: NOW,
    )

    async def read_history(*_args, **_kwargs):
        with actor_context_scope(h.owner):
            await h.products.interactive(
                h.rollout.rollout_id, "concurrent", "retry or check"
            )
        return []

    h.bot.get_session_messages.side_effect = read_history
    assert await harness.run_once() == {
        "scanned": 1,
        "sent": 0,
        "skipped": 1,
        "errors": 0,
    }
    # Only the first missing-work send happened; the observed epoch changed
    # during the read, so it cannot authorize a new missing/stale action.
    assert h.interactive.await_count == 1
    assert len(audit(h, "product_runtime.harness.claimed")) == 1


@pytest.mark.asyncio
async def test_history_backoff_occurs_only_between_failed_attempts(
    supervised, monkeypatch
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    sleep = AsyncMock()
    monkeypatch.setattr(harness_service, "_HISTORY_RETRY_DELAY", 1.0)
    monkeypatch.setattr(
        harness_service,
        "asyncio",
        SimpleNamespace(
            to_thread=asyncio.to_thread,
            sleep=sleep,
            CancelledError=asyncio.CancelledError,
        ),
    )
    h.bot.get_session_messages.side_effect = TimeoutError("private")
    assert (await h.harness.run_once())["sent"] == 1
    assert sleep.await_count == 3
    assert all(wait.args == (1.0,) for wait in sleep.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("created_age", "eligible"),
    [
        (timedelta(hours=12) - timedelta(seconds=1), True),
        (timedelta(hours=12), True),
        (timedelta(hours=12, seconds=1), False),
    ],
)
async def test_missing_work_keeps_existing_collet_creation_window(
    supervised, created_age, eligible
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    age_creation(h, created_age)
    h.bot.get_session_messages.return_value = []
    result = await h.harness.run_once()
    assert result["scanned"] == int(eligible)
    assert result["sent"] == int(eligible)
    assert h.bot.get_session_messages.await_count == int(eligible)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [S.RUN_FINISHED, S.REVIEWING, S.RUN_FAILED])
async def test_settled_or_reviewing_stage_does_not_trigger_history_probe(
    supervised, status
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    set_status(h, status)
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 0
    h.bot.get_session_messages.assert_not_awaited()
    h.interactive.assert_not_awaited()


@pytest.mark.asyncio
async def test_new_human_epoch_reopens_missing_work_once_without_a_new_stage(
    supervised,
):
    h = supervised
    age_state(h, timedelta(minutes=11))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    assert (await h.harness.run_once())["sent"] == 0
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "new-human", "progress?")
        assert (
            h.adapter.get_collet(h.collet.id).current().rollout_id
            == h.rollout.rollout_id
        )
    age_activity(h, timedelta(seconds=1))
    assert (await h.harness.run_once())["sent"] == 1
    assert (await h.harness.run_once())["sent"] == 0
    claims = audit(h, "product_runtime.harness.claimed")
    assert len(claims) == 2
    assert claims[0][0] != claims[1][0]
    assert h.interactive.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [600, 601])
async def test_redo_successor_gets_its_own_missing_work_grace(supervised, seconds):
    h = supervised
    age_state(h, timedelta(hours=7))
    h.bot.get_session_messages.return_value = []
    assert (await h.harness.run_once())["sent"] == 1
    proposal = json.loads(h.bot.get_run.return_value["result"]["content"])
    proposal.update(action="RE_DO", adjustment="retry task")
    proposal["stages"][0].update(action="RE_DO", adjustment="retry")
    h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
    with actor_context_scope(h.owner):
        await h.products.interactive(h.rollout.rollout_id, "human-redo", "retry task")
        successor = h.adapter.get_collet(h.collet.id).current()
    assert successor.rollout_id != h.rollout.rollout_id
    with h.db.orm_session() as session:
        for row in session.query(EventRow).filter_by(
            collet_rollout_id=successor.rollout_id,
            event_kind="product_runtime.stage.dispatched",
        ):
            row.gmt_create = NOW - timedelta(seconds=seconds)
    # Further harness feedback stays DO_NOTHING, isolating the timing rule.
    proposal.update(action="DO_NOTHING", adjustment="")
    proposal["stages"][0].update(action="DO_NOTHING", adjustment="")
    h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
    h.bot.get_session_messages.reset_mock()
    assert (await h.harness.run_once())["sent"] == int(seconds > 600)
    assert h.bot.get_session_messages.await_count == int(seconds > 600)
