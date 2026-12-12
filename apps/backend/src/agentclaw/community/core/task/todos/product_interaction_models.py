"""Stable local models for Todo Product Runtime interactions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from agentclaw.community.core.task.todos.artifact_models import TodoArtifactRecord


MAX_PRODUCT_INTERACTION_ID_LENGTH = 128
MAX_PRODUCT_INTERACTION_CLIENT_REQUEST_ID_LENGTH = 128
MAX_PRODUCT_INTERACTION_MESSAGE_LENGTH = 5000


class TodoProductInteractionKind(StrEnum):
    """Who initiated the request retained in this local fact."""

    HUMAN_MESSAGE = "human_message"
    STOP_REQUEST = "stop_request"
    GATE_FAILURE = "gate_failure"


class TodoProductInteractionDeliveryState(StrEnum):
    """Local delivery state; it never invents a Product runtime state."""

    SENDING = "sending"
    DELIVERY_UNKNOWN = "delivery_unknown"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"


BLOCKING_PRODUCT_INTERACTION_STATES = frozenset(
    {
        TodoProductInteractionDeliveryState.SENDING,
        TodoProductInteractionDeliveryState.DELIVERY_UNKNOWN,
        TodoProductInteractionDeliveryState.CANCEL_REQUESTED,
    }
)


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
    client_request_id: str | None = None
    collet_rollout_id: int | None = None
    expected_revision: int | None = None
    target_interaction_id: str | None = None
    response: TodoProductInteractionResponse | None = None
    failure_code: str | None = None
    attempt_count: int = 0
    next_retry_at: str | None = None
    delivery_deadline_at: str | None = None
    last_attempt_at: str | None = None


class TodoProductInteractionTimelineEventType(StrEnum):
    """Product facts displayed in the interaction history view."""

    TODO_STARTED = "todo_started"
    AUTOMATIC_ADJUSTMENT = "automatic_adjustment"
    STAGE_STARTED = "stage_started"
    PROGRESS = "progress"
    ARTIFACT = "artifact"
    CLARIFICATION_REQUIRED = "clarification_required"
    CLARIFICATION_RESULT = "clarification_result"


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
    clarification_ref: str | None = None
    clarification_question: str | None = None
    clarification_context: str | None = None
    clarification_result: str | None = None
    clarification_conclusion: str | None = None
    clarification_participants: tuple[str, ...] = ()
    confirmed_at: str | None = None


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
    timeline: TodoProductInteractionTimeline = TodoProductInteractionTimeline()
    artifacts: tuple[TodoArtifactRecord, ...] = ()


def build_product_interaction_id() -> str:
    """Generate a local identity also used as the protocol request id."""

    import uuid

    return f"tpi_{uuid.uuid4().hex}"


def build_gate_failure_interaction_id(todo_id: str, stage_rollout_id: int) -> str:
    """Build the idempotent identity for one failed gate handling attempt."""

    return f"gate_failure:{todo_id}:{stage_rollout_id}"


def build_stop_request_id(interaction_id: str) -> str:
    """Build the one deterministic stop identity for a target interaction."""

    return f"{interaction_id}:shutdown:v1"


def build_todo_stop_request_id(todo_id: str) -> str:
    """Build the durable identity for one whole-Todo shutdown request."""

    return f"todo_cancel:{todo_id}:v1"
