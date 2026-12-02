"""Stable local models for Todo Product Runtime interactions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


MAX_PRODUCT_INTERACTION_ID_LENGTH = 128
MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH = 5000


class TodoProductInteractionKind(StrEnum):
    """Who initiated the request retained in this local fact."""

    HUMAN_MESSAGE = "human_message"
    STOP_REQUEST = "stop_request"


class TodoProductInteractionDeliveryState(StrEnum):
    """Local delivery state; it never invents a Product runtime state."""

    SENDING = "sending"
    DELIVERING = "delivering"
    DELIVERY_UNKNOWN = "delivery_unknown"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"


BLOCKING_PRODUCT_INTERACTION_STATES = frozenset(
    {
        TodoProductInteractionDeliveryState.SENDING,
        TodoProductInteractionDeliveryState.DELIVERING,
        TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
        TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
    }
)

TERMINAL_PRODUCT_INTERACTION_STATES = frozenset(
    {
        TodoProductInteractionDeliveryState.SUCCEEDED,
        TodoProductInteractionDeliveryState.FAILED,
        TodoProductInteractionDeliveryState.TIMED_OUT,
        TodoProductInteractionDeliveryState.CANCELLED,
    }
)

IN_FLIGHT_PRODUCT_INTERACTION_STATES = frozenset(
    {
        TodoProductInteractionDeliveryState.SENDING,
        TodoProductInteractionDeliveryState.DELIVERING,
        TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
        TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
    }
)

FAILURE_REASON_MAX_LENGTH = 512


@dataclass(frozen=True)
class TodoProductInteractionResponse:
    """The bounded response returned synchronously by the Product protocol."""

    type: str
    message: str


@dataclass(frozen=True)
class TodoProductInteraction:
    """One Human request and, when available, the platform response."""

    interaction_id: str
    todo_id: str
    kind: TodoProductInteractionKind
    actor_id: str
    actor_name: str | None
    request_message: str
    delivery_state: TodoProductInteractionDeliveryState
    product_collet_id: int
    created_at: str
    updated_at: str
    collet_rollout_id: int | None = None
    expected_revision: int | None = None
    target_interaction_id: str | None = None
    response: TodoProductInteractionResponse | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    completed_at: str | None = None


class TodoProductInteractionTimelineEventType(StrEnum):
    """Product facts displayed in the interaction history view."""

    TODO_STARTED = "todo_started"
    STAGE_STARTED = "stage_started"
    PROGRESS = "progress"
    ARTIFACT = "artifact"


@dataclass(frozen=True)
class TodoProductInteractionTimelineEvent:
    """One concise Product fact outside the raw runtime session."""

    event_id: str
    todo_id: str
    event_type: TodoProductInteractionTimelineEventType
    occurred_at: str
    title: str
    stage_code: str | None = None
    stage_name: str | None = None
    description: str | None = None
    artifact_id: str | None = None
    rollout_id: int | None = None
    trigger_interaction_id: str | None = None


class TodoProductInteractionSessionSpeaker(StrEnum):
    """Stable speakers for user-visible Product interaction cards."""

    TODO_ASSISTANT = "todo_assistant"
    HUMAN = "human"


@dataclass(frozen=True)
class TodoProductInteractionSession:
    """One collapsible product dialog card, not a runtime session."""

    session_id: str
    speaker: TodoProductInteractionSessionSpeaker
    started_at: str
    actor_id: str | None = None
    actor_name: str | None = None
    interaction_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class TodoProductInteractionTimeline:
    """Concise history from Todo-local and Product-progress facts."""

    events: tuple[TodoProductInteractionTimelineEvent, ...] = ()
    sessions: tuple[TodoProductInteractionSession, ...] = ()
    error_code: str | None = None


@dataclass(frozen=True)
class TodoProductInteractionPage:
    """A stable interaction page plus system history and send projection."""

    items: tuple[TodoProductInteraction, ...]
    can_send: bool
    blocking_interaction_id: str | None
    timeline: TodoProductInteractionTimeline = (
        TodoProductInteractionTimeline()
    )


def build_product_interaction_id() -> str:
    """Generate a local identity also used as the protocol request id."""

    import uuid

    return f"tpi_{uuid.uuid4().hex}"


def build_stop_request_id(interaction_id: str) -> str:
    """Build the one deterministic stop identity for a target interaction."""

    return f"{interaction_id}:shutdown:v1"
