"""An abort during binding resolution must prevent all engine execution."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.core.repository.bot_run import OrmBotRunRepository
from secbaas.community.core.service.bot_run._executor import BotRunRequestExecutor

from .test_bot_run_executor import _api_key_repo, _binding, _queue_rec
from .test_worker import _mock_db_manager as _mock_db_manager
from .test_worker import db as db
from .test_worker import repo as repo


@pytest.mark.parametrize(
    "metadata",
    [
        {"request_type": "chat"},
        {"request_type": "chat", "stream": "true"},
        {"request_type": "inject"},
    ],
)
async def test_abort_during_binding_resolution_never_contacts_engine(
    repo, db, metadata
):
    run_id = "binding-abort"
    repo.insert_run(
        run_id=run_id,
        bot_id="bot-1",
        api_key_prefix="sk-",
        message_long="cancel this instruction",
        metadata=metadata,
    )
    resolving, release = asyncio.Event(), asyncio.Event()

    async def resolve_binding(**_):
        resolving.set()
        await release.wait()
        return _binding()

    resolver = MagicMock()
    resolver.resolve_binding = AsyncMock(side_effect=resolve_binding)
    selector = MagicMock()
    engine = selector.select.return_value
    engine.send_message = AsyncMock()
    engine.inject_message = AsyncMock()
    engine.send_message_stream = AsyncMock()
    executor = BotRunRequestExecutor(
        repo, resolver, selector, MagicMock(), MagicMock(), _api_key_repo(), MagicMock()
    )
    execution = asyncio.create_task(
        executor.execute(
            _queue_rec(run_id=run_id, bot_id="bot-1", session_id="session-1")
        )
    )
    try:
        await asyncio.wait_for(resolving.wait(), 2)
        assert repo.get_by_run_id(run_id).status == "PENDING"
        # A different replica persists the abort without cancelling this task.
        other_replica = OrmBotRunRepository(database=db)
        other_replica.begin_abort(run_id, "aborted by another replica")
        aborted = other_replica.get_by_run_id(run_id)
        assert aborted.status == "ABORTED"
        assert aborted.result_extra["abort_requires_engine"] is False
        other_replica.mark_abort_dispatched(run_id)
        release.set()
        await asyncio.wait_for(execution, 2)
    finally:
        execution.cancel()
        await asyncio.gather(execution, return_exceptions=True)

    selector.select.assert_not_called()
    engine.send_message.assert_not_awaited()
    engine.inject_message.assert_not_awaited()
    engine.send_message_stream.assert_not_called()
    result = repo.get_by_run_id(run_id)
    assert result.status == "ABORTED"
    assert result.error == "aborted by another replica"
    assert result.result_extra == {
        "abort_requires_engine": False,
        "abort_dispatched": True,
    }


@pytest.mark.parametrize(
    "status", ["PENDING", "RUNNING", "ABORTED", "COMPLETED", "FAILED"]
)
def test_execution_transition_reports_if_run_is_still_live(repo, status):
    repo.insert_run(
        run_id="transition",
        bot_id="bot-1",
        api_key_prefix="sk-",
        message_long="message",
        metadata=None,
    )
    assert repo.update_status("transition", status) is True
    live = status in {"PENDING", "RUNNING"}
    assert repo.update_status("transition", "RUNNING") is live
    assert repo.get_by_run_id("transition").status == ("RUNNING" if live else status)
    assert repo.update_status("missing", "RUNNING") is False
