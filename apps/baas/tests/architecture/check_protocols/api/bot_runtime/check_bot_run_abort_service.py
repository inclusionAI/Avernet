"""Cancellation API and durable worker structural conformance."""

from unittest.mock import MagicMock

from secbaas.community.api.bot_runtime import BotRunAbortService
from secbaas.community.core.service.bot_run import DefaultBotRunAbortService
from secbaas.community.core.service.bot_run._internal_protocols import (
    BotRunAbortSurface,
)
from secbaas.community.core.service.bot_run._worker import BotRequestWorker


def _check_worker_surface(worker: BotRequestWorker) -> BotRunAbortSurface:
    return worker


_abort_surface = _check_worker_surface(MagicMock(spec=BotRequestWorker))
_abort_service: BotRunAbortService = DefaultBotRunAbortService(
    abort_surface=_abort_surface,
    cancel_local_run=MagicMock(),
)
