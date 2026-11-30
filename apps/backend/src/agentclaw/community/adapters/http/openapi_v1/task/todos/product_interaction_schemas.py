"""Stable HTTP schemas for Todo Product interactions."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionRuntimeSession,
    TodoProductRuntimeSessionMessage,
)

TodoProductInteractionKindSchema = Literal["human_message", "stop_request"]
TodoProductInteractionDeliveryStateSchema = Literal[
    "sending",
    "delivery_unknown",
    "succeeded",
    "failed",
    "cancel_requested",
    "cancelled",
]


class CreateTodoProductInteractionRequest(BaseModel):
    """Human-owned request body; identity and request id are never accepted."""

    message: str = Field(
        min_length=1,
        max_length=5000,
        description="Human instruction sent to the current Product rollout.",
    )
    reply_to_interaction_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional identity of the latest interaction being replied to.",
    )


class TodoProductPlatformResponseSchema(BaseModel):
    """Bounded protocol response mapped only through its stable enum."""

    type: Literal["DO_NOTHING", "OPTIMIZE", "RE_DO", "SHUTDOWN"] = Field(
        description="Product runtime action.",
    )
    message: str = Field(description="Safe response text retained by Todo.")

    @classmethod
    def from_record(cls, record) -> "TodoProductPlatformResponseSchema":
        return cls(type=record.type, message=record.message)


class TodoProductInteractionResponseSchema(BaseModel):
    """One request/response dialog; protocol objects are never leaked."""

    interaction_id: str = Field(description="Local identity and protocol request id.")
    todo_id: str = Field(description="Owning Todo identity.")
    kind: TodoProductInteractionKindSchema = Field(description="Request kind.")
    actor_id: str = Field(description="Authenticated Human actor identity.")
    actor_name: str | None = Field(
        default=None,
        description="Human display-name snapshot when one is available.",
    )
    request_message: str = Field(description="Stored Human request text.")
    delivery_state: TodoProductInteractionDeliveryStateSchema = Field(
        description="Local delivery state, never a Product runtime state."
    )
    product_collet_id: int = Field(
        gt=0,
        description="Product Collet bound to this Todo interaction.",
    )
    collet_rollout_id: int | None = Field(
        default=None,
        description="Current rollout captured before the protocol call.",
    )
    expected_revision: int | None = Field(
        default=None,
        description="Revision fence captured by the Todo backend.",
    )
    target_interaction_id: str | None = Field(
        default=None,
        description="Previous interaction targeted by a reply or deterministic stop request.",
    )
    response: TodoProductPlatformResponseSchema | None = Field(
        default=None,
        description="Bounded synchronized platform response.",
    )
    failure_code: str | None = Field(
        default=None,
        description="Stable internal delivery failure code.",
    )
    created_at: str = Field(description="Local creation timestamp.")
    updated_at: str = Field(description="Last local delivery-state update timestamp.")

    @classmethod
    def from_record(cls, record: TodoProductInteraction) -> "TodoProductInteractionResponseSchema":
        return cls(
            interaction_id=record.interaction_id,
            todo_id=record.todo_id,
            kind=record.kind.value,
            actor_id=record.actor_id,
            actor_name=record.actor_name,
            request_message=record.request_message,
            delivery_state=record.delivery_state.value,
            product_collet_id=record.product_collet_id,
            collet_rollout_id=record.collet_rollout_id,
            expected_revision=record.expected_revision,
            target_interaction_id=record.target_interaction_id,
            response=(
                TodoProductPlatformResponseSchema.from_record(record.response)
                if record.response is not None
                else None
            ),
            failure_code=record.failure_code,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class TodoProductRuntimeSessionMessageSchema(BaseModel):
    """One runtime-session message shown as a Todo assistant message."""

    message_id: str = Field(description="Stable identity of one session message.")
    role: str = Field(description="Original runtime role retained for layout only.")
    content: str = Field(description="Complete runtime message text.")
    created_at: str | None = Field(
        default=None,
        description="Message creation time when the runtime supplies it.",
    )

    @classmethod
    def from_record(cls, record: TodoProductRuntimeSessionMessage) -> "TodoProductRuntimeSessionMessageSchema":
        return cls(
            message_id=record.message_id,
            role=record.role,
            content=record.content,
            created_at=record.created_at,
        )


class TodoProductInteractionRuntimeSessionSchema(BaseModel):
    """Runtime-session view visible before and during Human dialogs."""

    stage_rollout_id: int | None = Field(
        default=None,
        gt=0,
        description="Stage rollout that owns the displayed runtime session.",
    )
    session_id: str | None = Field(
        default=None,
        max_length=512,
        description="Runtime session identity, never used as a UI speaker name.",
    )
    messages: list[TodoProductRuntimeSessionMessageSchema] = Field(
        default_factory=list,
        description="Bounded runtime messages in runtime order.",
    )
    bound: bool = Field(description="Whether the runtime has a bound session route.")
    limit: int = Field(ge=1, le=200, description="Message-read limit used by Backend.")
    messages_complete: bool | None = Field(
        default=None,
        description="Whether the runtime confirms the bounded list is complete.",
    )
    error_code: str | None = Field(
        default=None,
        max_length=128,
        description="Stable error code when the runtime session cannot be read.",
    )

    @classmethod
    def from_record(cls, record: TodoProductInteractionRuntimeSession) -> "TodoProductInteractionRuntimeSessionSchema":
        return cls(
            stage_rollout_id=record.stage_rollout_id,
            session_id=record.session_id,
            messages=[
                TodoProductRuntimeSessionMessageSchema.from_record(message)
                for message in record.messages
            ],
            bound=record.bound,
            limit=record.limit,
            messages_complete=record.messages_complete,
            error_code=record.error_code,
        )


class TodoProductInteractionPageResponse(BaseModel):
    """Interaction page plus the product send lock."""

    items: list[TodoProductInteractionResponseSchema] = Field(
        description="Interactions in creation order.",
    )
    can_send: bool = Field(description="Whether a new Human request can be sent.")
    blocking_interaction_id: str | None = Field(
        default=None,
        description="Interaction currently blocking new input, if any.",
    )
    runtime_session: TodoProductInteractionRuntimeSessionSchema = Field(
        description="Current runtime session projected as the Todo assistant.",
    )

    @classmethod
    def from_record(cls, record) -> "TodoProductInteractionPageResponse":
        return cls(
            items=[TodoProductInteractionResponseSchema.from_record(item) for item in record.items],
            can_send=record.can_send,
            blocking_interaction_id=record.blocking_interaction_id,
            runtime_session=TodoProductInteractionRuntimeSessionSchema.from_record(
                record.runtime_session
            ),
        )
