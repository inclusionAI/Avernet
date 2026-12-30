"""DefaultBotRunAbortService unit tests: unified cancellation by session or run ID."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.bot_runtime import BotRunAbortService
from secbaas.community.core.service.bot_run import DefaultBotRunAbortService


class _Locks:
    @contextmanager
    def try_lock(self, **kwargs: Any):
        yield SimpleNamespace(acquired=True)


def _run(run_id: str, bot_id: str = "bot", **overrides: Any) -> SimpleNamespace:
    defaults: dict[str, Any] = {
        "run_id": run_id,
        "bot_id": bot_id,
        "status": "RUNNING",
        "metadata": None,
        "result_extra": {"session_id": "sess"},
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _service(
    *,
    runs: dict[str, SimpleNamespace] | None = None,
    queue_running: list[SimpleNamespace] | None = None,
    queue_terminal: list[SimpleNamespace] | None = None,
    queue_by_run: dict[str, SimpleNamespace] | None = None,
    after_abort: dict[str, SimpleNamespace] | None = None,
) -> tuple[DefaultBotRunAbortService, MagicMock, MagicMock, AsyncMock]:
    """Return (service, run_repo, queue_repo, notifier).

    ``after_abort`` holds the states a run takes once ``begin_abort`` ran.
    """
    run_repo = MagicMock()
    states = dict(runs or {})
    aborted: set[str] = set()

    def get_by_run_id(run_id: str):
        if run_id in aborted and after_abort and run_id in after_abort:
            return after_abort[run_id]
        return states.get(run_id)

    def begin_abort(run_id: str, reason: str) -> None:
        aborted.add(run_id)

    run_repo.get_by_run_id = MagicMock(side_effect=get_by_run_id)
    run_repo.begin_abort = MagicMock(side_effect=begin_abort)
    queue_repo = MagicMock()
    queue_repo.find_running_by_bot_session = MagicMock(return_value=queue_running or [])
    queue_repo.find_terminal_by_bot_session = MagicMock(
        return_value=queue_terminal or []
    )
    queue_repo.get_by_run_id = MagicMock(
        side_effect=lambda run_id: (queue_by_run or {}).get(run_id)
    )
    notifier = AsyncMock()
    service = DefaultBotRunAbortService(
        run_repository=run_repo,
        queue_repository=queue_repo,
        lock_service=_Locks(),
        engine_abort_notifier=notifier,
    )
    return service, run_repo, queue_repo, notifier


# ── abort_by_session_id ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_session_abort_cancels_each_running_queue_run():
    service, run_repo, queue_repo, notifier = _service(
        runs={
            "r1": _run("r1", result_extra={"session_id": "s-extra"}),
            "r2": _run("r2", result_extra={}),
        },
        queue_running=[SimpleNamespace(run_id="r1"), SimpleNamespace(run_id="r2")],
        queue_by_run={
            "r1": SimpleNamespace(session_id="sess-q"),
            "r2": SimpleNamespace(session_id="sess-q"),
        },
        after_abort={
            "r1": _run(
                "r1",
                status="ABORTED",
                result_extra={"session_id": "s-extra", "abort_requires_engine": True},
            ),
            "r2": _run(
                "r2", status="ABORTED", result_extra={"abort_requires_engine": True}
            ),
        },
    )

    result = await service.abort_by_session_id("bot", "sess")

    assert isinstance(service, BotRunAbortService)
    assert result.aborted is True
    assert result.aborted_run_ids == ["r1", "r2"]
    queue_repo.find_running_by_bot_session.assert_called_once_with("sess", "bot")
    assert run_repo.begin_abort.call_count == 2
    assert queue_repo.request_abort.call_count == 2
    # result_extra wins; the queue row only fills in a missing session.
    assert [c.args[0] for c in notifier.await_args_list] == ["s-extra", "sess-q"]


@pytest.mark.asyncio
async def test_session_abort_reports_terminal_and_skips_engine():
    service, run_repo, queue_repo, notifier = _service(
        queue_terminal=[SimpleNamespace(run_id="done")]
    )

    result = await service.abort_by_session_id("bot", "sess")

    assert result.aborted is False
    assert result.aborted_run_ids == []
    assert result.had_terminal is True
    run_repo.begin_abort.assert_not_called()
    notifier.assert_not_awaited()


@pytest.mark.asyncio
async def test_session_abort_without_records_is_noop():
    service, run_repo, _, _ = _service()

    result = await service.abort_by_session_id("bot", "sess")

    assert result.aborted is False
    assert result.had_terminal is False
    run_repo.get_by_run_id.assert_not_called()


@pytest.mark.asyncio
async def test_session_abort_empty_inputs_skip_lookup():
    service, _, queue_repo, _ = _service()

    assert (await service.abort_by_session_id("", "sess")).aborted is False
    assert (await service.abort_by_session_id("bot", "")).aborted is False
    queue_repo.find_running_by_bot_session.assert_not_called()


# ── abort_by_run_id ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["PENDING", "RUNNING"])
async def test_run_abort_cancels_pending_and_running_without_queue_row(status):
    service, run_repo, queue_repo, notifier = _service(
        runs={"r1": _run("r1", status=status)},
        after_abort={
            "r1": _run(
                "r1",
                status="ABORTED",
                # begin_abort records engine ownership for RUNNING runs only.
                result_extra={
                    "session_id": "sess",
                    "abort_requires_engine": status == "RUNNING",
                },
            )
        },
    )

    result = await service.abort_by_run_id("bot", "r1")

    assert result.aborted is True
    assert result.aborted_run_ids == ["r1"]
    run_repo.begin_abort.assert_called_once_with("r1", "aborted by owner")
    run_repo.mark_abort_dispatched.assert_called_once_with("r1")
    queue_repo.find_running_by_bot_session.assert_not_called()
    queue_repo.force_done.assert_not_called()
    # A PENDING run never reached the engine, so it is not notified.
    assert notifier.await_count == (1 if status == "RUNNING" else 0)


@pytest.mark.asyncio
async def test_run_abort_terminal_reports_had_terminal_without_side_effects():
    service, run_repo, queue_repo, notifier = _service(
        runs={"r1": _run("r1", status="COMPLETED")}
    )

    result = await service.abort_by_run_id("bot", "r1")

    assert result.aborted is False
    assert result.had_terminal is True
    run_repo.begin_abort.assert_not_called()
    run_repo.mark_abort_dispatched.assert_not_called()
    queue_repo.get_by_run_id.assert_not_called()
    notifier.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [None, _run("r1", bot_id="other")])
async def test_run_abort_unknown_or_foreign_bot_raises_key_error(run):
    service, run_repo, _, _ = _service(runs={"r1": run} if run else {})

    with pytest.raises(KeyError):
        await service.abort_by_run_id("bot", "r1")
    run_repo.begin_abort.assert_not_called()


@pytest.mark.asyncio
async def test_run_abort_completion_race_reports_not_aborted():
    service, _, _, _ = _service(
        runs={"r1": _run("r1")},
        after_abort={"r1": _run("r1", status="COMPLETED")},
    )

    result = await service.abort_by_run_id("bot", "r1")

    assert result.aborted is False
    assert result.aborted_run_ids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatched", [True, False], ids=["dispatched", "interrupted"])
async def test_run_abort_on_aborted_run_reports_terminal_or_resumes(dispatched):
    service, run_repo, queue_repo, notifier = _service(
        runs={
            "r1": _run(
                "r1",
                status="ABORTED",
                result_extra={
                    "session_id": "s-extra",
                    "abort_requires_engine": True,
                    "abort_dispatched": dispatched,
                },
            )
        },
        queue_by_run={"r1": SimpleNamespace(session_id="sess-q")},
    )

    result = await service.abort_by_run_id("bot", "r1")

    if dispatched:
        # A finished cancellation is terminal for API callers (410).
        assert result.aborted is False and result.had_terminal is True
        run_repo.begin_abort.assert_not_called()
        notifier.assert_not_awaited()
        queue_repo.force_done.assert_not_called()
        return
    # An interrupted cancellation is resumed: no re-begin, dispatch then publish.
    assert result.aborted is True and result.aborted_run_ids == ["r1"]
    run_repo.begin_abort.assert_not_called()
    run_repo.mark_abort_dispatched.assert_called_once_with("r1")
    notifier.assert_awaited_once_with("s-extra", "r1")
    queue_repo.force_done.assert_called_once_with("r1")


@pytest.mark.asyncio
async def test_abort_run_resumes_interrupted_abort_without_rebegin():
    # begin_abort already ran on another instance; only dispatch and publish remain.
    service, run_repo, queue_repo, notifier = _service(
        runs={
            "r1": _run(
                "r1",
                status="ABORTED",
                result_extra={"session_id": "s-extra", "abort_requires_engine": True},
            )
        },
        queue_by_run={"r1": SimpleNamespace(session_id="sess-q")},
    )

    await service._abort_run("r1")

    run_repo.begin_abort.assert_not_called()
    run_repo.mark_abort_dispatched.assert_called_once_with("r1")
    notifier.assert_awaited_once_with("s-extra", "r1")
    queue_repo.force_done.assert_called_once_with("r1")


@pytest.mark.asyncio
async def test_abort_run_skips_when_distributed_lock_is_held():
    held = True

    class Locks:
        @contextmanager
        def try_lock(self, **kwargs: Any):
            yield SimpleNamespace(acquired=not held)

    run_repo = MagicMock()
    run_repo.get_by_run_id = MagicMock(return_value=_run("r1"))
    service = DefaultBotRunAbortService(
        run_repository=run_repo,
        queue_repository=MagicMock(),
        lock_service=Locks(),
    )

    await service._abort_run("r1")

    run_repo.begin_abort.assert_not_called()
