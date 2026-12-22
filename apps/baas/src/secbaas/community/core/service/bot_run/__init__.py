"""Bot Run Application 模块

提供 Bot 对话的用例编排和 Binding 解析。
"""

from secbaas.community.core.repository.bot_run_queue import (
    BotRunQueueRecord,
    QueueStatus,
)
from secbaas.community.spi.bot.engine_adapter import extract_session_key_from_planned_id

from ._abort_service import DefaultBotRunAbortService
from ._async_chat_client import (
    AsyncChatClient,
    ConcurrentSessionError,
    NotConnectedError,
)
from ._async_chat_client_pool import AsyncChatClientPool
from ._async_session_client import AsyncSessionClient
from ._baas_service import BaasBotService, BaasBotServiceConfig
from ._binding_resolver import BotBindingResolver
from ._bot_concurrency import BotConcurrencyManager
from ._bot_run_utils import (
    BAAS_DEVICE_PROVIDERS,
    binding_data_to_info,
    build_caller_identity_metadata,
    extract_lifecycle_stage,
    extract_lifecycle_stage_from_tags,
    extract_session_id_from_record,
    parse_bot_id,
    parse_wait_result,
    resolve_bot_id,
    resolve_user_id,
    strip_agent_main_prefix,
)
from ._bot_service_selector import BotServiceSelector
from ._bot_websocket_client import BotWebSocketClient, ChatRequestError
from ._caller_service import CallerBotService
from ._chat_errors import RateLimitChatRequestError
from ._chat_failure import ChatFailure
from ._chat_result import ChatResult
from ._claw_service import BotServiceConfig, ClawBotService
from ._engine_adapter_registry import BotEngineAdapterRegistry
from ._executor import BotRunRequestExecutor, ResultGuardExecutor, SerializingExecutor
from ._internal_protocols import (
    AbortOutcome,
    BotRunAbortSurface,
    BotService,
    MessageDispatcher,
    PostRunCallback,
)
from ._noop_message_dispatcher import NoopMessageDispatcher
from ._queue_task_message_dispatcher import QueueTaskMessageDispatcher
from ._run_outcome import persist_run_failure, record_deliver_failure
from ._runner import BotBindingNotFoundError, BotRunner
from ._session_key_matcher import SessionKeyMatcher
from ._task_concurrency_pool import TaskConcurrencyPool, TaskConcurrencySlot
from ._task_message_dispatcher import TaskMessageDispatcher
from ._worker import BotRequestWorker, BotRequestWorkerConfig

__all__ = [
    "AsyncChatClient",
    "AsyncChatClientPool",
    "AsyncSessionClient",
    "BAAS_DEVICE_PROVIDERS",
    "BaasBotService",
    "BaasBotServiceConfig",
    "BotBindingNotFoundError",
    "BotBindingResolver",
    "DefaultBotRunAbortService",
    "BotServiceConfig",
    "BotWebSocketClient",
    "ChatFailure",
    "ChatRequestError",
    "ChatResult",
    "RateLimitChatRequestError",
    "ClawBotService",
    "CallerBotService",
    "ConcurrentSessionError",
    "NotConnectedError",
    "build_caller_identity_metadata",
    "binding_data_to_info",
    "BotRunner",
    "BotService",
    "BotServiceSelector",
    "BotEngineAdapterRegistry",
    "MessageDispatcher",
    "NoopMessageDispatcher",
    "QueueTaskMessageDispatcher",
    "persist_run_failure",
    "record_deliver_failure",
    "TaskConcurrencyPool",
    "TaskConcurrencySlot",
    "TaskMessageDispatcher",
    "SessionKeyMatcher",
    "resolve_user_id",
    "parse_bot_id",
    "resolve_bot_id",
    "extract_lifecycle_stage",
    "extract_lifecycle_stage_from_tags",
    "extract_session_id_from_record",
    "parse_wait_result",
    "BotRequestWorker",
    "BotRequestWorkerConfig",
    "BotConcurrencyManager",
    "BotRunRequestExecutor",
    "BotRunQueueRecord",
    "PostRunCallback",
    "QueueStatus",
    "ResultGuardExecutor",
    "SerializingExecutor",
    "AbortOutcome",
    "strip_agent_main_prefix",
    "BotRunAbortSurface",
    "extract_session_key_from_planned_id",
]
