"""Polling a reserved planning run cannot silently send or restart a session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotError,
)
from agentclaw.community.core.task.context_collab.l5_methods import (
    replanning_conversation as polling,
)
from agentclaw.community.core.task.context_collab.l5_methods.replanning_conversation import (
    wait_for_replanning_run,
)


@pytest.mark.asyncio
async def test_polling_waits_for_original_run_without_sending_another_message():
    final = {"status": "COMPLETED", "result": {"content": "decision"}}
    bot = SimpleNamespace(
        get_run=AsyncMock(side_effect=[{"status": "RUNNING"}, final]),
        send_message=AsyncMock(),
    )
    assert await wait_for_replanning_run(bot, "original-run", poll_interval=0) == final
    assert bot.get_run.await_count == 2
    assert all(call.args == ("original-run",) for call in bot.get_run.await_args_list)
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [None, [], {}, {"status": ""}, {"status": 1}])
async def test_malformed_run_is_an_error_not_a_new_planning_session(run):
    bot = SimpleNamespace(get_run=AsyncMock(return_value=run))
    with pytest.raises(ContextCollabValidationError):
        await wait_for_replanning_run(bot, "original-run", timeout=0)


@pytest.mark.asyncio
async def test_poll_timeout_keeps_the_original_delivery_without_resending():
    bot = SimpleNamespace(
        get_run=AsyncMock(return_value={"status": "RUNNING"}), send_message=AsyncMock()
    )
    with pytest.raises(OpenApiBotError, match="timeout"):
        await wait_for_replanning_run(bot, "original-run", timeout=0)
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["CANCELLED", "ABORTED"])
async def test_operator_terminal_states_stop_polling_instead_of_timing_out(terminal):
    """Cancelled/aborted runs must return, not poll to the 300s timeout.

    A run that stopped in an operator-requested terminal state used to be
    re-polled until the timeout raised OpenApiBotError, so its status and
    error_code never reached the structured ``replanning.bot.result`` log —
    the attribution gap flagged by the review of this branch.
    """
    final = {"status": terminal, "result": None, "error_code": None}
    bot = SimpleNamespace(
        get_run=AsyncMock(side_effect=[{"status": "RUNNING"}, dict(final)]),
        send_message=AsyncMock(),
    )
    assert await wait_for_replanning_run(bot, "original-run", poll_interval=0) == final
    assert bot.get_run.await_count == 2
    bot.send_message.assert_not_awaited()


@pytest.fixture
def polling_clock(monkeypatch):
    clock = SimpleNamespace(now=0.0)

    async def advance(seconds):
        clock.now += seconds

    clock.sleep = AsyncMock(side_effect=advance)
    monkeypatch.setattr(polling, "monotonic", lambda: clock.now)
    monkeypatch.setattr(polling, "asyncio", SimpleNamespace(sleep=clock.sleep))
    return clock


@pytest.mark.asyncio
async def test_default_timeout_is_300_seconds_with_five_second_polling(polling_clock):
    bot = SimpleNamespace(
        get_run=AsyncMock(return_value={"status": "RUNNING"}), send_message=AsyncMock()
    )
    with pytest.raises(OpenApiBotError, match="timeout"):
        await wait_for_replanning_run(bot, "original-run")
    assert polling_clock.now == 300
    assert polling_clock.sleep.await_args_list == [call(5)] * 60
    assert bot.get_run.await_args_list == [call("original-run")] * 61
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_after", [185, 295])
async def test_default_polling_accepts_completion_after_three_minutes(
    polling_clock, finish_after
):
    final = {"status": "COMPLETED", "result": {"content": "decision"}}
    bot = SimpleNamespace(
        get_run=AsyncMock(
            side_effect=lambda _: (
                final if polling_clock.now >= finish_after else {"status": "RUNNING"}
            )
        ),
        send_message=AsyncMock(),
    )
    assert await wait_for_replanning_run(bot, "original-run") == final
    assert polling_clock.now == finish_after
    assert polling_clock.sleep.await_args_list == [call(5)] * (finish_after // 5)
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_polling_timeout_and_interval_are_still_honored(polling_clock):
    bot = SimpleNamespace(get_run=AsyncMock(return_value={"status": "RUNNING"}))
    with pytest.raises(OpenApiBotError, match="timeout"):
        await wait_for_replanning_run(bot, "original-run", timeout=12, poll_interval=3)
    assert polling_clock.now == 12
    assert polling_clock.sleep.await_args_list == [call(3)] * 4
