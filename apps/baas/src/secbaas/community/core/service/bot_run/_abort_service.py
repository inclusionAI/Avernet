"""Transport-neutral Bot run cancellation service."""

from __future__ import annotations

from secbaas.community.api.bot_runtime import (
    BotRunAbortResult,
    BotRunAlreadyTerminatedError,
)
from secbaas.community.logger import get_logger

from ._internal_protocols import BotRunAbortSurface

logger = get_logger("core-bot-run")


class DefaultBotRunAbortService:
    """Cancel running runs through the durable BotRequestWorker surface."""

    def __init__(self, abort_surface: BotRunAbortSurface):
        self._abort_surface = abort_surface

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
