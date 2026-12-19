"""Open API request/response model definitions"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from secbaas.community.api import ApiResponse
from secbaas.community.api.bot_runtime import (
    MessageAttachment as DomainMessageAttachment,
)
from secbaas.community.api.bot_runtime import SessionRuntimeStatus


class RunRequest(BaseModel):
    """Single-turn conversation request model"""

    message: str = Field(..., description="User message content", min_length=1)
    metadata: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional metadata information."
            "Recognized keys: "
            "biz_task_id (str, optional): Caller-assigned business task identifier. Defaults to run_id when absent. "
            "biz_scene (str, optional): Business scene/category tag. Defaults to 'default' when absent."
            "user_id (str, optional): Acting user identity when delivering on behalf of a human; "
            "requires iam_token (or the authenticated IAM_TOKEN cookie) issued for user_id. "
            "iam_token (str, optional): Caller execution credential bound to user_id; the "
            "downstream caller-connection service verifies the credential subject equals "
            "user_id and fails closed on mismatch. Kept in memory only."
        ),
    )


class ExtraInfo(BaseModel):
    """Result extra information"""

    usage: dict[str, Any] | None = Field(
        default=None, description="Token usage information"
    )


class RunResultData(BaseModel):
    """Conversation result data"""

    content: str | None = Field(default=None, description="Bot reply content")
    extra: ExtraInfo | None = Field(
        default=None, description="Result extra information"
    )


class RunResultResponseData(BaseModel):
    """Run result response data"""

    run_id: str = Field(..., description="Run ID")
    bot_id: str = Field(..., description="Bot ID")
    session_id: str = Field(..., description="Session ID")
    status: str = Field(
        ...,
        description="Run status: pending/running/completed/failed/aborted/rate_limit",
    )
    created_at: datetime = Field(..., description="Creation time")
    completed_at: datetime | None = Field(default=None, description="Completion time")
    result: RunResultData | None = Field(
        default=None, description="Conversation result"
    )
    error: str | None = Field(default=None, description="Error information")


class RunResponseData(BaseModel):
    """Single-turn conversation response data"""

    run_id: str = Field(..., description="Run ID")


class RunResponse(ApiResponse[RunResponseData]):
    """Single-turn conversation standard response"""

    data: RunResponseData | None = Field(default=None, description="Response data")


class RunResultResponse(ApiResponse[RunResultResponseData]):
    """Run result query response"""

    data: RunResultResponseData | None = Field(
        default=None, description="Run result data"
    )


class RunAbortResponseData(BaseModel):
    """Run abort response data"""

    ok: bool = Field(
        default=True,
        description="Whether the abort request was accepted",
    )


class RunAbortResponse(ApiResponse[RunAbortResponseData]):
    """Run abort standard response"""

    data: RunAbortResponseData | None = Field(default=None, description="Response data")


class MessageAttachment(BaseModel):
    """Message attachment for Open API requests"""

    attachment_id: str = Field(..., description="Attachment unique ID", min_length=1)
    type: Literal["image", "file"] = Field(
        ..., description="Attachment type: image / file"
    )
    file_name: str = Field(..., description="File name", min_length=1)
    url: str = Field(
        ...,
        description="Download URL (temporary credential; do not persist)",
        min_length=1,
    )
    mime_type: str | None = Field(default=None, description="MIME type")
    size: int | None = Field(default=None, description="File size in bytes", ge=0)
    sha256: str | None = Field(default=None, description="SHA-256 checksum")
    expires_at: int | None = Field(
        default=None, description="Expiration time in milliseconds"
    )

    def to_domain(self) -> DomainMessageAttachment:
        """Convert the validated HTTP DTO to the transport-neutral domain model."""
        return DomainMessageAttachment(
            attachment_id=self.attachment_id,
            type=self.type,
            file_name=self.file_name,
            url=self.url,
            mime_type=self.mime_type,
            size=self.size,
            sha256=self.sha256,
            expires_at=self.expires_at,
        )


class MessageRequest(BaseModel):
    """Message delivery request model"""

    message: str = Field(..., description="User message content", min_length=1)
    bot_id: str = Field(..., description="Bot unique identifier", min_length=1)
    callback_url: str | None = Field(default=None, description="Callback URL")
    message_id: str | None = Field(default=None, description="Message ID")
    attachments: list[MessageAttachment] | None = Field(
        default=None, description="Attachment list"
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional metadata information."
            "Recognized keys: "
            "biz_task_id (str, optional): Caller-assigned business task identifier. Defaults to run_id when absent. "
            "biz_scene (str, optional): Business scene/category tag. Defaults to 'default' when absent. "
            "user_id (str, optional): Acting user identity when delivering on behalf of a human; "
            "requires iam_token (or the authenticated IAM_TOKEN cookie) issued for user_id. "
            "iam_token (str, optional): Caller execution credential bound to user_id; the "
            "downstream caller-connection service verifies the credential subject equals "
            "user_id and fails closed on mismatch. Kept in memory only. "
            "eval_id (str, optional): Eval environment routing identifier, injected from X-Eval-Id header. "
            "default_tag (str, optional): Eval environment tag, injected from X-Agentclaw-Default-Tag header. "
            "bot_options.lifecycle_stage (str, optional): Bot lifecycle stage, set to 'eval' for eval routing."
        ),
    )


class StreamMessageRequest(BaseModel):
    """Streaming message delivery request model"""

    message: str = Field(..., description="User message content", min_length=1)
    bot_id: str = Field(..., description="Bot unique identifier", min_length=1)
    attachments: list[MessageAttachment] | None = Field(
        default=None, description="Attachment list"
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional metadata information."
            "Recognized keys: "
            "biz_task_id (str, optional): Caller-assigned business task identifier. Defaults to run_id when absent. "
            "biz_scene (str, optional): Business scene/category tag. Defaults to 'default' when absent. "
            "user_id (str, optional): Acting user identity when delivering on behalf of a human; "
            "requires iam_token (or the authenticated IAM_TOKEN cookie) issued for user_id. "
            "iam_token (str, optional): Caller execution credential bound to user_id; the "
            "downstream caller-connection service verifies the credential subject equals "
            "user_id and fails closed on mismatch. Kept in memory only. "
            "eval_id (str, optional): Eval environment routing identifier, injected from X-Eval-Id header. "
            "default_tag (str, optional): Eval environment tag, injected from X-Agentclaw-Default-Tag header. "
            "bot_options.lifecycle_stage (str, optional): Bot lifecycle stage, set to 'eval' for eval routing."
        ),
    )


class InteractionResolveParams(BaseModel):
    """Validated parameters for ``interaction.resolve``."""

    session_key: str = Field(..., alias="sessionKey", min_length=1)
    interaction_id: str = Field(..., alias="interactionId", min_length=1)
    decision: str = Field(..., min_length=1)

    model_config = {"populate_by_name": True, "extra": "forbid"}


class InteractionResolveEnvelope(BaseModel):
    """HTTP uplink envelope for ``interaction.resolve``."""

    type: Literal["req"]
    id: str = Field(..., min_length=1, description="Client request id")
    method: Literal["interaction.resolve"]
    params: InteractionResolveParams

    model_config = {"extra": "forbid"}


class InteractionResolveAcceptedPayload(BaseModel):
    interaction_id: str = Field(..., alias="interactionId")
    accepted: Literal[True] = True
    delivery_status: Literal["queued"] = Field(default="queued", alias="deliveryStatus")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class InteractionResolveError(BaseModel):
    code: str
    message: str


class InteractionResolveSuccessEnvelope(BaseModel):
    type: Literal["res"] = "res"
    id: str
    ok: Literal[True] = True
    payload: InteractionResolveAcceptedPayload


class InteractionResolveErrorEnvelope(BaseModel):
    type: Literal["res"] = "res"
    id: str
    ok: Literal[False] = False
    error: InteractionResolveError


InteractionResolveResponse = (
    InteractionResolveSuccessEnvelope | InteractionResolveErrorEnvelope
)


class MessageResponseData(BaseModel):
    """Message delivery response data"""

    message_id: str = Field(
        ..., description="Message ID, used for tracking delivery status"
    )
    session_id: str | None = Field(default=None, description="Session ID")


class MessageResponse(ApiResponse[MessageResponseData]):
    """Message delivery standard response"""

    data: MessageResponseData | None = Field(default=None, description="Response data")


class MessageResultData(BaseModel):
    """Message result data"""

    content: str | None = Field(default=None, description="Bot reply content")
    extra: ExtraInfo | None = Field(
        default=None, description="Result extra information"
    )


class MessageResultResponseData(BaseModel):
    """Message result response data"""

    message_id: str = Field(..., description="Message ID")
    bot_id: str = Field(..., description="Bot ID")
    session_id: str = Field(..., description="Session ID")
    status: str = Field(
        ...,
        description="Message status: pending/running/completed/failed/aborted/rate_limit",
    )
    created_at: datetime = Field(..., description="Creation time")
    completed_at: datetime | None = Field(default=None, description="Completion time")
    result: MessageResultData | None = Field(
        default=None, description="Message processing result"
    )
    error: str | None = Field(default=None, description="Error information")


class MessageResultResponse(ApiResponse[MessageResultResponseData]):
    """Message result query response"""

    data: MessageResultResponseData | None = Field(
        default=None, description="Message result data"
    )


class MessagePollResponseData(MessageResultResponseData):
    """Open API polling result; not used by Gateway."""

    error_code: str | None = Field(
        description="Original error code or DEFAULT for FAILED; null otherwise"
    )


class MessagePollResponse(ApiResponse[MessagePollResponseData]):
    """Open API message polling response."""

    data: MessagePollResponseData | None = Field(
        default=None, description="Message result data"
    )


class MessageAbortResponseData(BaseModel):
    """Message abort response data"""

    aborted: bool = Field(description="Whether at least one running run was aborted")
    aborted_run_ids: list[str] = Field(
        default_factory=list,
        description="IDs of runs actually aborted by this request",
    )


class MessageAbortResponse(ApiResponse[MessageAbortResponseData]):
    """Message abort response"""

    data: MessageAbortResponseData | None = Field(
        default=None, description="Response data"
    )


class SessionQueryResponseData(BaseModel):
    """Session query response data"""

    session_id: str = Field(..., description="Session ID")
    bot_id: str = Field(..., description="Bot ID")
    status: str = Field(..., description="Session status")
    created_at: datetime | None = Field(default=None, description="Creation time")
    updated_at: datetime | None = Field(default=None, description="Update time")


class SessionQueryResponse(ApiResponse[SessionQueryResponseData]):
    """Session query standard response"""

    data: SessionQueryResponseData | None = Field(
        default=None, description="Session query data"
    )


class MessageItem(BaseModel):
    """Message item"""

    id: str | None = Field(default=None, description="Message ID")
    session_id: str | None = Field(default=None, description="Session ID")
    role: str = Field(..., description="Message role: user / assistant / tool_result")
    content: str | None = Field(default=None, description="Message text content")
    meta: dict[str, Any] | None = Field(default=None, description="Message metadata")
    created_at: str | None = Field(
        default=None, description="Message creation time (ISO 8601)"
    )
    history_meta: dict[str, Any] | None = Field(
        default=None, description="Historical message metadata"
    )


class SessionMessagesResponseData(BaseModel):
    """Session message list response data"""

    session_id: str = Field(..., description="Session ID")
    messages: list[MessageItem] = Field(
        default_factory=list, description="Message list"
    )
    total: int = Field(default=0, description="Total messages")
    has_more: bool = Field(default=False, description="Whether there are more messages")


class SessionMessagesResponse(ApiResponse[SessionMessagesResponseData]):
    """Session message list standard response"""

    data: SessionMessagesResponseData | None = Field(
        default=None, description="Session message data"
    )


class SessionListItem(BaseModel):
    """Single session item in list response."""

    session_id: str = Field(..., description="Session ID")
    bot_id: str = Field(..., description="Bot ID")
    status: str = Field(..., description="Session status")
    created_at: datetime | None = Field(default=None, description="Creation time")
    updated_at: datetime | None = Field(default=None, description="Update time")


class SessionListResponseData(BaseModel):
    """Session list response data."""

    items: list[SessionListItem] = Field(
        default_factory=list, description="Session list"
    )
    total: int = Field(default=0, description="Total sessions")
    has_more: bool = Field(default=False, description="Whether there are more sessions")


class SessionListResponse(ApiResponse[SessionListResponseData]):
    """Session list standard response."""

    data: SessionListResponseData | None = Field(
        default=None, description="Response data"
    )


class SessionRuntimeStatusResponse(ApiResponse[SessionRuntimeStatus]):
    """Live observation, not a persisted message result."""

    data: SessionRuntimeStatus | None = None
