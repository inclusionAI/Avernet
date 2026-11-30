"""Polling a reserved planning run cannot silently send or restart a session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotError,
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
