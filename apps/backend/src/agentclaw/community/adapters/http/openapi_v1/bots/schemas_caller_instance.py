"""Independent Caller observation and user-scoped recovery envelopes."""

from pydantic import BaseModel, Field


class CallerInstanceStatus(BaseModel):
    """Independent Caller allocation and current runtime liveness."""

    exists: bool = Field(description="A Caller UUID is registered, including after release.")
    alive: bool = Field(description="The registered Caller currently has an ACTIVE healthy device.")


class CallerRecoveryStatus(BaseModel):
    """Whether the existing Caller has completed recovery and is healthy."""

    ready: bool = Field(description="Whether the Caller recovery is complete and the runtime is healthy. False means recovery is still in progress.")


class ConversationCallerStatus(CallerInstanceStatus):
    """Conversation-scoped observation also distinguishes an in-flight publication."""

    preparing: bool = Field(description="Whether the registered Caller has a publication in progress. False also covers an unallocated Caller.")
