"""Independent Caller observation and user-scoped recovery envelopes."""

from pydantic import BaseModel, Field


class CallerInstanceStatus(BaseModel):
    """Independent Caller allocation and current runtime liveness."""

    exists: bool = Field(description="A Caller UUID is registered, including after release.")
    alive: bool = Field(description="The registered Caller currently has an ACTIVE healthy device.")


class CallerRecoveryStatus(BaseModel):
    """Whether the existing Caller has completed recovery and is healthy."""

    ready: bool


class ConversationCallerStatus(CallerInstanceStatus):
    """Conversation-scoped observation also distinguishes an in-flight publication."""

    preparing: bool
