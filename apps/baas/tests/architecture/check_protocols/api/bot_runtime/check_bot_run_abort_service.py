"""Cancellation API and unified abort service structural conformance."""

from unittest.mock import MagicMock

from secbaas.community.api.bot_runtime import BotRunAbortService
from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRepository
from secbaas.community.core.service.bot_run import DefaultBotRunAbortService
from secbaas.community.core.service.distributed_lock import DistributedLockService

# Assign value, will trigger mypy type check
_abort_service: BotRunAbortService = DefaultBotRunAbortService(
    run_repository=MagicMock(spec=BotRunRepository),
    queue_repository=MagicMock(spec=BotRunQueueRepository),
    lock_service=MagicMock(spec=DistributedLockService),
    cancel_local_run=MagicMock(),
    engine_abort_notifier=MagicMock(),
)
