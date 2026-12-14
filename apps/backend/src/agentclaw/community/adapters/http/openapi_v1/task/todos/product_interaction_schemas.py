"""Stable HTTP schemas for Todo Product interactions."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionSession,
    TodoProductInteractionTimeline,
    TodoProductInteractionTimelineEvent,
)

from .schemas import TodoArtifactRecordResponse

TodoProductInteractionKindSchema = Literal["human_message", "stop_request", "gate_failure"]
TodoProductInteractionDeliveryStateSchema = Literal[
    "sending",
    "delivery_unknown",
    "succeeded",
    "failed",
    "cancel_requested",
    "cancelled",
]
TodoProductInteractionTimelineEventTypeSchema = Literal[
    "todo_started",
    "automatic_adjustment",
    "stage_started",
    "progress",
    "artifact",
    "clarification_required",
    "clarification_result",
]


class CreateTodoProductInteractionRequest(BaseModel):
    """Human-owned request body; identity and request id are never accepted."""

    client_request_id: str = Field(
        min_length=1,
        max_length=128,
        description="Client-generated idempotency identity reused for request retries.",
    )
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
    client_request_id: str | None = Field(
        default=None,
        description="Client-generated idempotency identity when supplied.",
    )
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
    def from_record(
        cls, record: TodoProductInteraction
    ) -> "TodoProductInteractionResponseSchema":
        return cls(
            interaction_id=record.interaction_id,
            client_request_id=record.client_request_id,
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


class TodoProductInteractionTimelineEventSchema(BaseModel):
    """One concise system fact shown in the interaction history."""

    event_id: str = Field(description="Stable projection identity.")
    todo_id: str = Field(description="Owning Todo identity.")
    event_type: TodoProductInteractionTimelineEventTypeSchema = Field(
        description="System history event kind.",
    )
    occurred_at: str = Field(description="Best-known UTC event timestamp.")
    title: str = Field(description="Concise user-facing event label.")
    stage_code: str | None = Field(
        default=None,
        description="User-visible stage identity when the event belongs to one stage.",
    )
    stage_name: str | None = Field(
        default=None,
        description="User-visible stage name when the event belongs to one stage.",
    )
    description: str | None = Field(
        default=None,
        description="Bounded secondary description; omitted when unhelpful.",
    )
    artifact_id: str | None = Field(
        default=None,
        description="Stable content-bearing artifact identity when one exists.",
    )
    rollout_id: int | None = Field(
        default=None,
        description="Product rollout version owning this event.",
    )
    trigger_interaction_id: str | None = Field(
        default=None,
        description="Human interaction that triggered this rollout event.",
    )
    clarification_ref: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Stable Product clarification event reference.",
    )
    clarification_question: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Question raised by the Product runtime clarification.",
    )
    clarification_context: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Stored context explaining the clarification request.",
    )
    clarification_result: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Outcome returned by the Product runtime.",
    )
    clarification_conclusion: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Human-readable conclusion derived from the clarification.",
    )
    clarification_participants: list[str] = Field(
        default_factory=list,
        exclude_if=lambda value: not value,
        description="Actor identities that supplied clarification information.",
    )
    confirmed_at: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Timestamp recorded when the clarification was confirmed.",
    )

    @classmethod
    def from_record(
        cls, record: TodoProductInteractionTimelineEvent
    ) -> "TodoProductInteractionTimelineEventSchema":
        return cls(
            event_id=record.event_id,
            todo_id=record.todo_id,
            event_type=record.event_type.value,
            occurred_at=record.occurred_at,
            title=record.title,
            stage_code=record.stage_code,
            stage_name=record.stage_name,
            description=record.description,
            artifact_id=record.artifact_id,
            rollout_id=record.rollout_id,
            trigger_interaction_id=record.trigger_interaction_id,
            clarification_ref=record.clarification_ref,
            clarification_question=record.clarification_question,
            clarification_context=record.clarification_context,
            clarification_result=record.clarification_result,
            clarification_conclusion=record.clarification_conclusion,
            clarification_participants=list(record.clarification_participants),
            confirmed_at=record.confirmed_at,
        )


TodoProductInteractionSessionSpeakerSchema = Literal["todo_assistant", "human"]


class TodoProductInteractionSessionSchema(BaseModel):
    """One collapsible Product dialog card, not a runtime session."""

    session_id: str = Field(description="Stable product interaction-card identity.")
    speaker: TodoProductInteractionSessionSpeakerSchema = Field(
        description="Stable card speaker: the default assistant or a Human actor.",
    )
    started_at: str = Field(description="Card start timestamp.")
    actor_id: str | None = Field(
        default=None,
        description="Human identity for a Human-initiated card.",
    )
    actor_name: str | None = Field(
        default=None,
        description="Human display name for a Human-initiated card.",
    )
    interaction_ids: list[str] = Field(
        description="Interaction facts belonging to this card.",
    )
    event_ids: list[str] = Field(
        description="Product history events belonging to this card.",
    )

    @classmethod
    def from_record(
        cls, record: TodoProductInteractionSession
    ) -> "TodoProductInteractionSessionSchema":
        return cls(
            session_id=record.session_id,
            speaker=record.speaker.value,
            started_at=record.started_at,
            actor_id=record.actor_id,
            actor_name=record.actor_name,
            interaction_ids=list(record.interaction_ids),
            event_ids=list(record.event_ids),
        )


class TodoProductInteractionTimelineSchema(BaseModel):
    """Product history without exposing the raw runtime session."""

    events: list[TodoProductInteractionTimelineEventSchema] = Field(
        description="System timeline in chronological order.",
    )
    sessions: list[TodoProductInteractionSessionSchema] = Field(
        description="Collapsible product dialog cards in chronological order.",
    )
    error_code: str | None = Field(
        default=None,
        max_length=128,
        description="Stable error code when runtime-derived history is unavailable.",
    )

    @classmethod
    def from_record(
        cls, record: TodoProductInteractionTimeline
    ) -> "TodoProductInteractionTimelineSchema":
        return cls(
            events=[
                TodoProductInteractionTimelineEventSchema.from_record(event)
                for event in record.events
            ],
            sessions=[
                TodoProductInteractionSessionSchema.from_record(session)
                for session in record.sessions
            ],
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
    timeline: TodoProductInteractionTimelineSchema = Field(
        description="Concise Product history projected for the interaction view.",
    )
    artifacts: list[TodoArtifactRecordResponse] = Field(
        description="Historical Product artifacts usable by the interaction timeline.",
    )

    @classmethod
    def from_record(cls, record) -> "TodoProductInteractionPageResponse":
        return cls(
            items=[
                TodoProductInteractionResponseSchema.from_record(item)
                for item in record.items
            ],
            can_send=record.can_send,
            blocking_interaction_id=record.blocking_interaction_id,
            timeline=TodoProductInteractionTimelineSchema.from_record(record.timeline),
            artifacts=[
                TodoArtifactRecordResponse.from_record(artifact)
                for artifact in record.artifacts
            ],
        )
