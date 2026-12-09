"""Closed product lifecycle vocabulary; stop is a separate persisted fact."""

from enum import Enum


class StatusEnum(str, Enum):
    CREATE = "CREATE"
    RUNNING = "RUNNING"
    RUN_FINISHED = "RUN_FINISHED"
    REVIEWING = "REVIEWING"
    RUN_FAILED = "RUN_FAILED"
    ACCEPTANCE_SUCCEED = "ACCEPTANCE_SUCCEED"
    ACCEPTANCE_FAILED = "ACCEPTANCE_FAILED"


class EventTypeEnum(str, Enum):
    RUN_FINISHED = "RUN_FINISHED"
    RUN_FAILED = "RUN_FAILED"
    ACCEPTANCE_SUCCEED = "ACCEPTANCE_SUCCEED"
    ACCEPTANCE_FAILED = "ACCEPTANCE_FAILED"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"


# The legacy progress protocol keeps a closed transition vocabulary. A
# clarification event is a Runtime fact but never a progress transition, so
# callers that iterate progress types must use this subset explicitly.
PROGRESS_EVENT_TYPES = (
    EventTypeEnum.RUN_FINISHED,
    EventTypeEnum.RUN_FAILED,
    EventTypeEnum.ACCEPTANCE_SUCCEED,
    EventTypeEnum.ACCEPTANCE_FAILED,
)


class AdjustTypeEnum(str, Enum):
    DO_NOTHING = "DO_NOTHING"
    OPTIMIZE = "OPTIMIZE"
    RE_DO = "RE_DO"
    SHUTDOWN = "SHUTDOWN"
