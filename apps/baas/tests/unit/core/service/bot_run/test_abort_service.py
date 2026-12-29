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


def _service_for_run_id(outcome):
    surface = MagicMock()
    surface.abort_run_by_id = AsyncMock(return_value=outcome)
    cancel_local_run = MagicMock()
    service = DefaultBotRunAbortService(
        abort_surface=surface, cancel_local_run=cancel_local_run
    )
    return service, surface, cancel_local_run


@pytest.mark.asyncio
async def test_abort_run_by_id_aborts_and_cancels_local_run():
    service, surface, cancel_local_run = _service_for_run_id(
        MagicMock(aborted_run_ids=["run-1"], had_terminal=False)
    )

    result = await service.abort_run_by_id("run-1")

    assert result.aborted is True
    assert result.aborted_run_ids == ["run-1"]
    surface.abort_run_by_id.assert_awaited_once_with("run-1")
    cancel_local_run.assert_called_once_with("run-1")


@pytest.mark.asyncio
async def test_abort_run_by_id_completion_race_does_not_cancel_local_run():
    service, _, cancel_local_run = _service_for_run_id(
        MagicMock(aborted_run_ids=[], had_terminal=False)
    )

    result = await service.abort_run_by_id("run-1")

    assert result.aborted is False
    assert result.aborted_run_ids == []
    cancel_local_run.assert_not_called()


@pytest.mark.asyncio
async def test_abort_run_by_id_terminal_run_raises_domain_error():
    service, _, cancel_local_run = _service_for_run_id(
        MagicMock(aborted_run_ids=[], had_terminal=True)
    )

    with pytest.raises(BotRunAlreadyTerminatedError) as exc_info:
        await service.abort_run_by_id("run-1")

    assert exc_info.value.http_status == 410
    cancel_local_run.assert_not_called()


@pytest.mark.asyncio
async def test_abort_run_by_id_unknown_run_propagates_key_error():
    service, _, _ = _service_for_run_id(MagicMock())
    service._abort_surface.abort_run_by_id = AsyncMock(side_effect=KeyError("run-x"))

    with pytest.raises(KeyError):
        await service.abort_run_by_id("run-x")
