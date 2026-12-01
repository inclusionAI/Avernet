"""
Publish management domain types.

Package mirrors the existing api/{domain}/ pattern:
- _enums.py: StrEnum classes
- _models.py: Pydantic models
- _exceptions.py: Domain exceptions
"""

from ._enums import (
    BatchStatus,
    PublishEventType,
    PublishRecordResult,
    PublishStage,
    PublishStatus,
    PublishType,
    RestartScope,
)
from ._exceptions import PublishConflictError, PublishNotFoundError
from ._models import (
    DEFAULT_CALLBACK_TIMEOUT_SECONDS,
    DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS,
    ApprovalAction,
    BatchDeviceProgress,
    BatchResult,
    BotPublishSummary,
    DeviceCallbackRequest,
    DeviceOperationResult,
    DrainResult,
    ExclusiveUpdateTarget,
    ForceSuccessResult,
    ProgressSummary,
    ProgressTimeline,
    PublishBatchConfig,
    PublishBatchResponse,
    PublishConfig,
    PublishCreate,
    PublishListResponse,
    PublishProgressResponse,
    PublishRecordResponse,
    PublishResponse,
    RestoreBotResult,
    StageConfig,
    StageProgress,
    UpdateBotStatusResult,
    UpdateDeviceStatusResult,
    serialize_hook_result,
)
from ._protocols import PublishAdminService, PublishService

__all__ = [
    "ApprovalAction",
    "ForceSuccessResult",
    "PublishAdminService",
    "PublishService",
    "UpdateBotStatusResult",
    "UpdateDeviceStatusResult",
    "BatchDeviceProgress",
    "BatchResult",
    "BatchStatus",
    "BotPublishSummary",
    "DEFAULT_CALLBACK_TIMEOUT_SECONDS",
    "DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS",
    "DeviceCallbackRequest",
    "DeviceOperationResult",
    "DrainResult",
    "ExclusiveUpdateTarget",
    "ProgressSummary",
    "ProgressTimeline",
    "PublishBatchConfig",
    "PublishBatchResponse",
    "PublishConfig",
    "PublishConflictError",
    "PublishCreate",
    "PublishEventType",
    "PublishListResponse",
    "PublishNotFoundError",
    "PublishProgressResponse",
    "PublishRecordResponse",
    "PublishRecordResult",
    "PublishResponse",
    "PublishStage",
    "PublishStatus",
    "PublishType",
    "RestartScope",
    "RestoreBotResult",
    "StageConfig",
    "StageProgress",
    "serialize_hook_result",
]
