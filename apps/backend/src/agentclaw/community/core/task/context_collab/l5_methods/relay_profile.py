"""L5 Relay Method Profile values (ACCS-306 local extension).

Relay is an L5 collaboration method in which a Baton is passed sequentially
between agents.  Each leg owner decides the remaining gap and the next holder
itself; there is no central planning authority and no pre-authored stage graph.
This module owns only transport-free values and state-machine rules.  Runtime
orchestration lives in :mod:`relay_runner`.

The profile follows the ACCS-305 method-extension rules: it reuses the L4
Task/Activity/Query/Message/Artifact/Decision primitives, keeps ``Query``
side-effect free, and never turns a capability match into an authorization
grant.  It is intentionally frozen so persisted/read projections cannot mutate
a committed handoff in place.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)

MAX_LEGS_LIMIT = 100
MAX_SECONDS = 7 * 24 * 60 * 60
MAX_ARTIFACTS = 200
MAX_TEXT = 16_384


def _text(value: object, owner: str, *, maximum: int = MAX_TEXT) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContextCollabValidationError(f"{owner} must be a non-empty string")
    if len(value) > maximum:
        raise ContextCollabValidationError(f"{owner} exceeds {maximum} characters")
    return value


def _optional_text(value: object, owner: str, *, maximum: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ContextCollabValidationError(f"{owner} must be a string")
    if len(value) > maximum:
        raise ContextCollabValidationError(f"{owner} exceeds {maximum} characters")
    return value


def _positive_int(value: object, owner: str, *, maximum: int) -> int:
    if type(value) is not int or value < 1 or value > maximum:
        raise ContextCollabValidationError(
            f"{owner} must be an integer in 1..{maximum}"
        )
    return value


def _aware(value: object, owner: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ContextCollabValidationError(f"{owner} must be timezone-aware")
    return value


def _unique_texts(
    value: object, owner: str, *, maximum_items: int = 100
) -> tuple[str, ...]:
    if type(value) is not tuple:
        raise ContextCollabValidationError(f"{owner} must be a tuple")
    if len(value) > maximum_items:
        raise ContextCollabValidationError(f"{owner} exceeds {maximum_items} items")
    result: list[str] = []
    for item in value:
        text = _text(item, owner, maximum=256)
        if text in result:
            raise ContextCollabValidationError(f"{owner} contains duplicates")
        result.append(text)
    return tuple(result)


class BatonState(str, Enum):
    """The single Baton lifecycle; terminal states never transition again."""

    READY = "READY"
    RUNNING = "RUNNING"
    HANDING_OFF = "HANDING_OFF"
    AWAITING_NEXT = "AWAITING_NEXT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class HandoffState(str, Enum):
    PROPOSED = "PROPOSED"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    TIMED_OUT = "TIMED_OUT"


class RelayRunnerState(str, Enum):
    INITIATING = "INITIATING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class RelayLegState(str, Enum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"


BATON_TRANSITIONS: dict[BatonState, frozenset[BatonState]] = {
    BatonState.READY: frozenset(
        {
            BatonState.RUNNING,
            BatonState.HANDING_OFF,
            BatonState.CANCELLED,
            BatonState.FAILED,
        }
    ),
    BatonState.RUNNING: frozenset(
        {
            BatonState.HANDING_OFF,
            BatonState.COMPLETED,
            BatonState.FAILED,
            BatonState.CANCELLED,
        }
    ),
    BatonState.HANDING_OFF: frozenset(
        {
            BatonState.READY,
            BatonState.AWAITING_NEXT,
            BatonState.FAILED,
            BatonState.CANCELLED,
        }
    ),
    BatonState.AWAITING_NEXT: frozenset(
        {BatonState.HANDING_OFF, BatonState.FAILED, BatonState.CANCELLED}
    ),
    BatonState.COMPLETED: frozenset(),
    BatonState.FAILED: frozenset(),
    BatonState.CANCELLED: frozenset(),
}

HANDOFF_TRANSITIONS: dict[HandoffState, frozenset[HandoffState]] = {
    HandoffState.PROPOSED: frozenset(
        {HandoffState.ACCEPTED, HandoffState.DECLINED, HandoffState.TIMED_OUT}
    ),
    HandoffState.ACCEPTED: frozenset(),
    HandoffState.DECLINED: frozenset(),
    HandoffState.TIMED_OUT: frozenset(),
}

RUNNER_TRANSITIONS: dict[RelayRunnerState, frozenset[RelayRunnerState]] = {
    RelayRunnerState.INITIATING: frozenset(
        {RelayRunnerState.RUNNING, RelayRunnerState.FAILED, RelayRunnerState.CANCELLED}
    ),
    RelayRunnerState.RUNNING: frozenset(
        {
            RelayRunnerState.COMPLETED,
            RelayRunnerState.FAILED,
            RelayRunnerState.CANCELLED,
        }
    ),
    RelayRunnerState.COMPLETED: frozenset(),
    RelayRunnerState.FAILED: frozenset(),
    RelayRunnerState.CANCELLED: frozenset(),
}


def validate_baton_transition(current: BatonState, target: BatonState) -> None:
    if not isinstance(current, BatonState) or not isinstance(target, BatonState):
        raise ContextCollabValidationError("Baton states must be typed values")
    if target not in BATON_TRANSITIONS[current]:
        raise ContextCollabValidationError(
            f"illegal Baton transition: {current.value} -> {target.value}"
        )


def validate_handoff_transition(current: HandoffState, target: HandoffState) -> None:
    if not isinstance(current, HandoffState) or not isinstance(target, HandoffState):
        raise ContextCollabValidationError("Handoff states must be typed values")
    if target not in HANDOFF_TRANSITIONS[current]:
        raise ContextCollabValidationError(
            f"illegal Handoff transition: {current.value} -> {target.value}"
        )


def validate_runner_transition(
    current: RelayRunnerState, target: RelayRunnerState
) -> None:
    if not isinstance(current, RelayRunnerState) or not isinstance(
        target, RelayRunnerState
    ):
        raise ContextCollabValidationError("RelayRunner states must be typed values")
    if target not in RUNNER_TRANSITIONS[current]:
        raise ContextCollabValidationError(
            f"illegal RelayRunner transition: {current.value} -> {target.value}"
        )


@dataclass(frozen=True)
class RelayAgentQuery:
    """L2 search/recommendation inputs for the next leg holder.

    A query is a decision input only.  It never selects, authorizes or binds an
    agent; those effects happen later through ``Handoff`` and ``AcceptBaton``.
    """

    required_capabilities: tuple[str, ...] = ()
    preferred_agent_tags: tuple[str, ...] = ()
    allow_fallback: bool = True
    max_candidates: int = 10

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "required_capabilities",
            _unique_texts(self.required_capabilities, "required_capabilities"),
        )
        object.__setattr__(
            self,
            "preferred_agent_tags",
            _unique_texts(self.preferred_agent_tags, "preferred_agent_tags"),
        )
        if type(self.allow_fallback) is not bool:
            raise ContextCollabValidationError("allow_fallback must be a boolean")
        _positive_int(self.max_candidates, "max_candidates", maximum=50)


@dataclass(frozen=True)
class RelayCompletionCriteria:
    """Optional, non-binding completion reference authored for later legs."""

    description: str
    artifact_patterns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _text(self.description, "completion_criteria.description", maximum=4096)
        object.__setattr__(
            self,
            "artifact_patterns",
            _unique_texts(
                self.artifact_patterns, "completion_criteria.artifact_patterns"
            ),
        )


@dataclass(frozen=True)
class RelayCandidate:
    """One side-effect-free L2 match result; not a selection or authorization."""

    agent: AgentRef
    score: float
    reason: str = ""
    capability_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.agent, AgentRef):
            raise ContextCollabValidationError("candidate requires an AgentRef")
        if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
            raise ContextCollabValidationError("candidate score must be numeric")
        if not 0.0 <= float(self.score) <= 1.0:
            raise ContextCollabValidationError("candidate score must be within 0..1")
        if not isinstance(self.reason, str) or len(self.reason) > 4096:
            raise ContextCollabValidationError("candidate reason is invalid")
        if type(self.capability_refs) is not tuple or any(
            not isinstance(item, str) or not item.strip()
            for item in self.capability_refs
        ):
            raise ContextCollabValidationError(
                "candidate capability_refs must be non-empty strings"
            )


@dataclass(frozen=True)
class RelayConfig:
    """Bounded Relay task configuration; applies to one Relay MethodBinding."""

    max_legs: int = 10
    deadline_secs: int = 7200
    leg_timeout_secs: int = 1800
    initial_agent_query: RelayAgentQuery = RelayAgentQuery()
    completion_criteria: RelayCompletionCriteria | None = None
    auto_terminate_on_idle_secs: int = 3600

    def __post_init__(self) -> None:
        _positive_int(self.max_legs, "max_legs", maximum=MAX_LEGS_LIMIT)
        _positive_int(self.deadline_secs, "deadline_secs", maximum=MAX_SECONDS)
        _positive_int(self.leg_timeout_secs, "leg_timeout_secs", maximum=MAX_SECONDS)
        _positive_int(
            self.auto_terminate_on_idle_secs,
            "auto_terminate_on_idle_secs",
            maximum=MAX_SECONDS,
        )
        if self.leg_timeout_secs > self.deadline_secs:
            raise ContextCollabValidationError(
                "leg_timeout_secs cannot exceed deadline_secs"
            )
        if self.auto_terminate_on_idle_secs > self.deadline_secs:
            raise ContextCollabValidationError(
                "auto_terminate_on_idle_secs cannot exceed deadline_secs"
            )
        if not isinstance(self.initial_agent_query, RelayAgentQuery):
            raise ContextCollabValidationError(
                "initial_agent_query must be a RelayAgentQuery"
            )
        if self.completion_criteria is not None and not isinstance(
            self.completion_criteria, RelayCompletionCriteria
        ):
            raise ContextCollabValidationError(
                "completion_criteria must be a RelayCompletionCriteria or None"
            )


@dataclass(frozen=True)
class HandoffSummary:
    """A compact, immutable view of one completed leg for carried context."""

    sequence: int
    agent: AgentRef
    summary: str

    def __post_init__(self) -> None:
        _positive_int(self.sequence, "handoff summary sequence", maximum=MAX_LEGS_LIMIT)
        if not isinstance(self.agent, AgentRef):
            raise ContextCollabValidationError("handoff summary requires an AgentRef")
        _text(self.summary, "handoff summary text", maximum=2048)


@dataclass(frozen=True)
class CarriedContext:
    """What the previous leg leaves for the next holder.

    ``summary`` and ``gap_analysis`` are the minimum mandatory handoff facts;
    artifacts are references, never copied bytes.
    """

    summary: str
    gap_analysis: str
    suggestion: str = ""
    key_artifacts: tuple[str, ...] = ()
    handoff_history: tuple[HandoffSummary, ...] = ()

    def __post_init__(self) -> None:
        _text(self.summary, "carried_context.summary")
        _optional_text(self.gap_analysis, "carried_context.gap_analysis")
        _optional_text(self.suggestion, "carried_context.suggestion")
        object.__setattr__(
            self,
            "key_artifacts",
            _unique_texts(
                self.key_artifacts, "key_artifacts", maximum_items=MAX_ARTIFACTS
            ),
        )
        if type(self.handoff_history) is not tuple or any(
            not isinstance(item, HandoffSummary) for item in self.handoff_history
        ):
            raise ContextCollabValidationError(
                "handoff_history must be a tuple of HandoffSummary values"
            )


@dataclass(frozen=True)
class HandoffRecord:
    handoff_id: str
    from_agent: AgentRef
    to_agent: AgentRef | None
    from_sequence: int
    to_sequence: int
    reason: str
    context_snapshot_ref: str
    handed_off_at: datetime
    accepted_at: datetime | None = None
    state: HandoffState = HandoffState.PROPOSED
    decline_reason: str = ""

    def __post_init__(self) -> None:
        _text(self.handoff_id, "handoff_id", maximum=256)
        if not isinstance(self.from_agent, AgentRef):
            raise ContextCollabValidationError("handoff requires from_agent")
        if self.to_agent is not None and not isinstance(self.to_agent, AgentRef):
            raise ContextCollabValidationError("handoff to_agent must be an AgentRef")
        _positive_int(self.from_sequence, "from_sequence", maximum=MAX_LEGS_LIMIT)
        _positive_int(self.to_sequence, "to_sequence", maximum=MAX_LEGS_LIMIT)
        if self.to_sequence <= self.from_sequence:
            raise ContextCollabValidationError(
                "handoff to_sequence must be greater than from_sequence"
            )
        _text(self.reason, "handoff reason", maximum=4096)
        _text(self.context_snapshot_ref, "context_snapshot_ref", maximum=512)
        _aware(self.handed_off_at, "handed_off_at")
        if self.accepted_at is not None:
            _aware(self.accepted_at, "accepted_at")
        if not isinstance(self.state, HandoffState):
            raise ContextCollabValidationError("handoff state must be typed")
        _optional_text(self.decline_reason, "decline_reason", maximum=4096)

    def accept(self, at: datetime) -> "HandoffRecord":
        validate_handoff_transition(self.state, HandoffState.ACCEPTED)
        return replace(
            self, state=HandoffState.ACCEPTED, accepted_at=_aware(at, "accepted_at")
        )

    def decline(self, reason: str = "") -> "HandoffRecord":
        _text(reason, "decline reason", maximum=4096)
        validate_handoff_transition(self.state, HandoffState.DECLINED)
        return replace(self, state=HandoffState.DECLINED, decline_reason=reason)

    def time_out(self) -> "HandoffRecord":
        validate_handoff_transition(self.state, HandoffState.TIMED_OUT)
        return replace(self, state=HandoffState.TIMED_OUT)


@dataclass(frozen=True)
class Baton:
    baton_id: str
    relay_binding_ref: str
    task_ref: str
    sequence: int
    carried_context: CarriedContext
    current_holder: AgentRef | None
    accepted_at: datetime | None
    lease_until: datetime | None
    handoff_log: tuple[HandoffRecord, ...]
    state: BatonState
    max_legs: int
    deadline: datetime
    leg_timeout_secs: int = 1800
    auto_terminate_on_idle_secs: int = 3600
    agent_query: RelayAgentQuery = RelayAgentQuery()
    termination_reason: str = ""
    completion_criteria: RelayCompletionCriteria | None = None

    def __post_init__(self) -> None:
        _text(self.baton_id, "baton_id", maximum=256)
        _text(self.relay_binding_ref, "relay_binding_ref", maximum=512)
        _text(self.task_ref, "task_ref", maximum=512)
        _positive_int(self.sequence, "baton sequence", maximum=MAX_LEGS_LIMIT)
        if not isinstance(self.carried_context, CarriedContext):
            raise ContextCollabValidationError("baton requires a CarriedContext")
        if self.current_holder is not None and not isinstance(
            self.current_holder, AgentRef
        ):
            raise ContextCollabValidationError("current_holder must be an AgentRef")
        if self.accepted_at is not None:
            _aware(self.accepted_at, "baton accepted_at")
        if self.lease_until is not None:
            _aware(self.lease_until, "baton lease_until")
        if type(self.handoff_log) is not tuple or any(
            not isinstance(item, HandoffRecord) for item in self.handoff_log
        ):
            raise ContextCollabValidationError("handoff_log must be HandoffRecords")
        if not isinstance(self.state, BatonState):
            raise ContextCollabValidationError("baton state must be typed")
        _positive_int(self.max_legs, "baton max_legs", maximum=MAX_LEGS_LIMIT)
        _aware(self.deadline, "baton deadline")
        _positive_int(
            self.leg_timeout_secs, "baton leg_timeout_secs", maximum=MAX_SECONDS
        )
        _positive_int(
            self.auto_terminate_on_idle_secs,
            "baton auto_terminate_on_idle_secs",
            maximum=MAX_SECONDS,
        )
        if not isinstance(self.agent_query, RelayAgentQuery):
            raise ContextCollabValidationError("baton agent_query must be typed")
        _optional_text(self.termination_reason, "termination_reason")
        if self.state is BatonState.RUNNING:
            if self.current_holder is None or self.lease_until is None:
                raise ContextCollabValidationError(
                    "RUNNING baton requires a holder and lease"
                )
        if self.state is BatonState.READY and self.current_holder is None:
            raise ContextCollabValidationError("READY baton requires a holder")

    @property
    def latest_handoff(self) -> HandoffRecord | None:
        return self.handoff_log[-1] if self.handoff_log else None


@dataclass(frozen=True)
class RelayLeg:
    sequence: int
    agent: AgentRef
    summary: str
    gap_analysis: str
    suggestion: str
    artifact_refs: tuple[str, ...]
    started_at: datetime
    completed_at: datetime | None
    state: RelayLegState

    def __post_init__(self) -> None:
        _positive_int(self.sequence, "leg sequence", maximum=MAX_LEGS_LIMIT)
        if not isinstance(self.agent, AgentRef):
            raise ContextCollabValidationError("leg requires an AgentRef")
        _text(self.summary, "leg summary")
        _optional_text(self.gap_analysis, "leg gap_analysis")
        _optional_text(self.suggestion, "leg suggestion")
        object.__setattr__(
            self,
            "artifact_refs",
            _unique_texts(
                self.artifact_refs, "artifact_refs", maximum_items=MAX_ARTIFACTS
            ),
        )
        _aware(self.started_at, "leg started_at")
        if self.completed_at is not None:
            _aware(self.completed_at, "leg completed_at")
        if not isinstance(self.state, RelayLegState):
            raise ContextCollabValidationError("leg state must be typed")


@dataclass(frozen=True)
class RelayOperationRecord:
    """Idempotency ledger entry bound to an operation kind and request digest."""

    operation_id: str
    kind: str
    request_digest: str
    result_query_id: str = ""
    result_candidates: tuple[RelayCandidate, ...] = ()

    def __post_init__(self) -> None:
        _text(self.operation_id, "operation_id", maximum=256)
        _text(self.kind, "operation kind", maximum=64)
        _text(self.request_digest, "operation digest", maximum=128)
        _optional_text(self.result_query_id, "result_query_id", maximum=256)
        if type(self.result_candidates) is not tuple or any(
            not isinstance(item, RelayCandidate) for item in self.result_candidates
        ):
            raise ContextCollabValidationError(
                "result_candidates must be RelayCandidate values"
            )


@dataclass(frozen=True)
class RelayRunner:
    """The durable aggregate for one Relay binding."""

    runner_id: str
    relay_binding_ref: str
    task_ref: str
    baton: Baton
    state: RelayRunnerState
    created_at: datetime
    revision: int
    legs: tuple[RelayLeg, ...] = ()
    completed_at: datetime | None = None
    operations: tuple[RelayOperationRecord, ...] = ()
    last_query_id: str = ""
    last_query_candidates: tuple[RelayCandidate, ...] = ()
    last_query_at: datetime | None = None

    def __post_init__(self) -> None:
        _text(self.runner_id, "runner_id", maximum=256)
        _text(self.relay_binding_ref, "relay_binding_ref", maximum=512)
        _text(self.task_ref, "task_ref", maximum=512)
        if not isinstance(self.baton, Baton):
            raise ContextCollabValidationError("runner requires a Baton")
        if not isinstance(self.state, RelayRunnerState):
            raise ContextCollabValidationError("runner state must be typed")
        _aware(self.created_at, "runner created_at")
        if type(self.revision) is not int or not 0 <= self.revision <= 2**31 - 1:
            raise ContextCollabValidationError(
                "runner revision must be an integer in 0..2147483647"
            )
        if type(self.legs) is not tuple or any(
            not isinstance(item, RelayLeg) for item in self.legs
        ):
            raise ContextCollabValidationError("legs must be RelayLeg values")
        if self.completed_at is not None:
            _aware(self.completed_at, "runner completed_at")
        if type(self.operations) is not tuple or any(
            not isinstance(item, RelayOperationRecord) for item in self.operations
        ):
            raise ContextCollabValidationError(
                "operations must be RelayOperationRecord values"
            )
        ids = [item.operation_id for item in self.operations]
        if len(set(ids)) != len(ids):
            raise ContextCollabValidationError("duplicate relay operation id")
        if self.last_query_at is not None:
            _aware(self.last_query_at, "last_query_at")
        if type(self.last_query_candidates) is not tuple or any(
            not isinstance(item, RelayCandidate) for item in self.last_query_candidates
        ):
            raise ContextCollabValidationError(
                "last_query_candidates must be RelayCandidate values"
            )

    @property
    def applied_operations(self) -> tuple[str, ...]:
        return tuple(item.operation_id for item in self.operations)

    @property
    def is_terminal(self) -> bool:
        return self.state in {
            RelayRunnerState.COMPLETED,
            RelayRunnerState.FAILED,
            RelayRunnerState.CANCELLED,
        }


def baton_to(
    baton: Baton,
    state: BatonState,
    **changes: object,
) -> Baton:
    """Return a validated Baton transition; callers own persistence."""

    validate_baton_transition(baton.state, state)
    return replace(baton, state=state, **changes)


def runner_to(
    runner: RelayRunner,
    state: RelayRunnerState,
    **changes: object,
) -> RelayRunner:
    validate_runner_transition(runner.state, state)
    return replace(runner, state=state, **changes)
