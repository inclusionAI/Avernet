"""Transport-neutral Bot run cancellation service."""

from __future__ import annotations

from collections.abc import Callable

from secbaas.community.api.bot_runtime import (
    BotRunAbortResult,
    BotRunAlreadyTerminatedError,
)
from secbaas.community.logger import get_logger

from ._internal_protocols import BotRunAbortSurface

logger = get_logger("core-bot-run")


class DefaultBotRunAbortService:
    """Cancel running runs through the durable BotRequestWorker surface."""

    def __init__(
        self, abort_surface: BotRunAbortSurface, cancel_local_run: Callable[[str], None]
    ):
        self._abort_surface = abort_surface
        self._cancel_local_run = cancel_local_run

    async def abort_run(self, run_id: str) -> None:
        await self._abort_surface.abort_run(run_id)
        self._cancel_local_run(run_id)

    async def abort_run_by_id(self, run_id: str) -> BotRunAbortResult:
        """Abort exactly one run by ID and report whether it was affected.

        Resolves the run directly instead of through queue work items, so it
        also covers non-queue dispatchers and pending work. Unknown run IDs
        propagate ``KeyError``; terminal runs raise 410.
        """
        outcome = await self._abort_surface.abort_run_by_id(run_id)

        if outcome.had_terminal:
            raise BotRunAlreadyTerminatedError()
        if outcome.aborted_run_ids:
            self._cancel_local_run(run_id)

        logger.info(
            "[bot_run.abort] run_id=%s aborted=%s",
            run_id,
            bool(outcome.aborted_run_ids),
        )
        return BotRunAbortResult(
            aborted=bool(outcome.aborted_run_ids),
            aborted_run_ids=list(outcome.aborted_run_ids),
        )

    async def abort_runs_by_session(
        self, session_id: str, bot_id: str
    ) -> BotRunAbortResult:
        """Abort RUNNING runs for the target bot/session pair.

        The worker marks runs ``ABORTED``, writes the cross-instance abort
        signal, finishes queue work, cancels the local task on its owner, and
        best-effort notifies the engine. Empty inputs and unknown bot/session
        combinations are best-effort no-ops.
        """
        outcome = await self._abort_surface.abort_runs_by_session(session_id, bot_id)

        if outcome.had_terminal:
            raise BotRunAlreadyTerminatedError(session_id)

        logger.info(
            "[bot_run.abort] session_id=%s bot_id=%s aborted_run_ids=%s",
            session_id,
            bot_id,
            outcome.aborted_run_ids,
        )
        return BotRunAbortResult(
            aborted=bool(outcome.aborted_run_ids),
            aborted_run_ids=list(outcome.aborted_run_ids),
        )
