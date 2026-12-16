"""DefaultBotRunAbortService unit tests."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.bot_runtime import (
    BotRunAbortService,
    BotRunAlreadyTerminatedError,
)
from secbaas.community.core.service.bot_run import DefaultBotRunAbortService


def _service(outcome):
    surface = MagicMock()
    surface.abort_runs_by_session = AsyncMock(return_value=outcome)
    return DefaultBotRunAbortService(
        abort_surface=surface, cancel_local_run=MagicMock()
    ), surface


@pytest.mark.asyncio
async def test_aborts_running_runs():
    service, surface = _service(
        MagicMock(aborted_run_ids=["run-1", "run-2"], had_terminal=False)
    )

    assert isinstance(service, BotRunAbortService)
    result = await service.abort_runs_by_session("session-1", "bot-1")

    assert result.aborted is True
    assert result.aborted_run_ids == ["run-1", "run-2"]
    surface.abort_runs_by_session.assert_awaited_once_with("session-1", "bot-1")


@pytest.mark.asyncio
async def test_no_running_run_is_best_effort():
    service, surface = _service(MagicMock(aborted_run_ids=[], had_terminal=False))

    result = await service.abort_runs_by_session("session-1", "bot-1")

    assert result.aborted is False
    assert result.aborted_run_ids == []


@pytest.mark.asyncio
async def test_terminal_run_raises_domain_error():
    service, _ = _service(MagicMock(aborted_run_ids=[], had_terminal=True))

    with pytest.raises(BotRunAlreadyTerminatedError) as exc_info:
        await service.abort_runs_by_session("session-1", "bot-1")

    assert exc_info.value.session_id == "session-1"
    assert exc_info.value.http_status == 410
