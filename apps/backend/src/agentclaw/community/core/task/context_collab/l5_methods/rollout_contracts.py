"""Lower-layer durable execution contracts; no dependency on L6 configuration."""

from .multi_rollout_contracts import MultiRolloutRunRecord, StageAdjustment
from ..errors import ContextCollabValidationError as Invalid

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_binding import (
    MethodBinding,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_composition import (
    MethodCompositionEdge,
)


@dataclass(frozen=True)
class CompiledStage:
    name: str
    candidates: tuple[AgentRef, ...]
    depends_on: tuple[str, ...]
    conditions: tuple[str, ...]
    review_required: bool = False
    need_manual_review: bool = False
    stage_instruction: str = ""

    def __post_init__(self) -> None:
        if type(self.need_manual_review) is not bool:
            raise Invalid("need_manual_review must be a boolean")
        if type(self.stage_instruction) is not str:
            raise Invalid("stage_instruction must be text")
        if len(self.stage_instruction) > 4000:
            raise Invalid("stage_instruction exceeds 4000 characters")


@dataclass(frozen=True)
class SessionRoute:
    provider: str
    session_id: str
    bot_id: str
    owner_id: str
    lifecycle_stage: str
    run_id: str


@dataclass(frozen=True)
class ClarificationRecord:
    """Durable requirement-clarification facts bound to one Stage session."""

    event_ref: str
    stage_rollout_id: int
    todo_id: str
    question: str
    context: str
    route: SessionRoute
    result: str | None = None
    conclusion: str | None = None
    participants: tuple[str, ...] = ()
    confirmed_at: str | None = None
    closed: bool = False
    required_at: str | None = None
    result_at: str | None = None


@dataclass
class StageRecord:
    stage_id: int
    attempt: str = ""
    lease_until: int = 0
    route: SessionRoute | None = None
    reused_from: int | None = None
    dispatch_state: str = "pending"
    # A target for the next send, not an already-bound run of this Stage.
    continuation: SessionRoute | None = None


@dataclass
class RuntimeSnapshot:
    collet: Collet
    owner: PrincipalRef
    revision: int
    current_rollout_id: int
    rollouts: list[ColletRollout]
    records: list[StageRecord]
    specs: tuple[CompiledStage, ...]
    bindings: tuple[MethodBinding, ...]
    relations: tuple[MethodCompositionEdge, ...]
    execution_ref: str
    acceptance_ref: str
    overall_acceptance: str
    stopped: bool = False
    parents: dict[str, int] = field(default_factory=dict)

    multi: MultiRolloutRunRecord | None = None

    def current(self) -> ColletRollout:
        return next(r for r in self.rollouts if r.rollout_id == self.current_rollout_id)


@dataclass(frozen=True)
class CurrentColletView:
    """Authorized focused read of the persisted current rollout.

    This is a projection carrier, not a partially validated RuntimeSnapshot.
    Callers must not treat `multi_rollout_control` presence or absence as an
    execution authority; the service validates access before transferring data.
    """

    owner: PrincipalRef
    revision: int
    current_rollout_id: int
    stopped: bool
    rollout: ColletRollout
    multi_rollout_control: dict[str, Any] | None = None


@dataclass(frozen=True)
class Adjustment:
    type: AdjustTypeEnum
    message: str
    stages: tuple[str, ...] = ()
    instruction: str = ""
    stage_adjustments: tuple[StageAdjustment, ...] = ()


@dataclass(frozen=True)
class ReportContext:
    """Trusted caller and idempotency identity; execution comes from the stage."""

    actor: ActorContext
    request_id: str


@runtime_checkable
class ProductRuntimeAuthorization(Protocol):
    def check(self, action: str, context: ActorContext, owner: PrincipalRef) -> None:
        """Validate the trusted caller for an operation, independent of ownership.

        The public runtime policy accepts authenticated actors in the repository's
        tenant/environment scope. Stored ownership is execution/audit metadata,
        not an operation allowlist. Candidate Bot identity validation is separate.
        """
        ...

    def check_candidate(
        self, candidate: AgentRef, context: ActorContext, snapshot: RuntimeSnapshot
    ) -> None:
        """Validate a configured Bot identity in the current tenant/environment.

        No caller/Collet-owner equality is required. Invalid or unavailable Bot
        identities raise ContextCollabValidationError; candidate-local denial
        raises Forbidden. The driver filters these outcomes before random choice;
        database/infrastructure failures must propagate, not become exclusions.
        """
        ...


@runtime_checkable
class RolloutExecutionPort(Protocol):
    def require(
        self, execution_ref: str, acceptance_ref: str, stages: tuple[CompiledStage, ...]
    ) -> None: ...
    async def start(
        self,
        execution_ref: str,
        candidate: AgentRef,
        content: str,
        attempt: str,
        context: ActorContext,
        *,
        continuation: SessionRoute | None = None,
    ) -> SessionRoute:
        """Send the frozen Stage task text unchanged, keyed by the stored attempt.

        New dispatches use readable task/predecessor/acceptance sections and an
        event-report reminder, including the frozen need_manual_review flag
        (default false) and a nonempty stage instruction prepended to the task
        description. An optional continuation pins the original Bot,
        owner, lifecycle and session while using a NEW attempt/message/run key.
        No continuation means a new session. Reconciliation reuses the originally reserved
        content verbatim, including legacy JSON, under the same provider key.
        """
        ...

    async def resume(
        self,
        route: SessionRoute,
        content: str,
        message_id: str,
        context: ActorContext,
    ) -> SessionRoute:
        """Continue the exact persisted Stage session and return its new provider run."""
        ...

    async def observe(self, route: SessionRoute) -> str:
        """Return RUNNING / RUN_FINISHED / RUN_FAILED from real runtime facts."""
        ...

    async def cancel(self, route: SessionRoute) -> bool: ...
    async def verify(
        self,
        acceptance_ref: str,
        route: SessionRoute,
        conditions: tuple[str, ...],
        artifacts: list[Artifact],
        acceptances: list[AcceptanceResult],
        context: ActorContext,
    ) -> None:
        """Raise on unverifiable evidence or untrusted acceptance identity."""
        ...


@runtime_checkable
class RolloutInteractionPort(Protocol):
    async def propose(
        self, snapshot: RuntimeSnapshot, content: str, context: ActorContext
    ) -> Adjustment:
        """Return a proposal only; concurrent retries may evaluate it again.

        Durable planner-conversation reservation/binding is allowed independently
        of rollout revisions. Do not mutate workflow state, accept feedback or
        dispatch/cancel worker runs here. The caller atomically commits the
        accepted proposal and outbox behind receipt/CAS.
        """
        ...


@runtime_checkable
class StageSessionMessagesPort(Protocol):
    async def read(self, route: SessionRoute, limit: int) -> list[Any]: ...


@runtime_checkable
class RolloutRepository(Protocol):
    def get_collet(self, collet_id: int) -> RuntimeSnapshot: ...
    def locate(self, identity: int, kind: str) -> RuntimeSnapshot: ...
    def replay(
        self, request_id: str, operation: str, payload: dict, context: ActorContext
    ) -> dict | None: ...
    def save(
        self,
        snapshot: RuntimeSnapshot,
        revision: int,
        *,
        receipt: tuple[str, str, dict, ActorContext, dict] | None = None,
        intents: tuple[dict, ...] = (),
        successor: tuple[str, set[str]] | None = None,
        acquire_slot: tuple[int, int] | None = None,
        release_slots: tuple[int, ...] = (),
    ) -> dict | None: ...
    def late_delivery(
        self, collet_id: int, stage_id: int, attempt: str, route: SessionRoute
    ) -> None: ...
    def pending_intents(self, limit: int = 20) -> list[dict]: ...
    def claim_intent(self, identity: int) -> str: ...
    def finish_intent(self, identity: int, state: str, fence: str = "") -> None: ...
    def get_open_clarification(
        self, stage_rollout_id: int
    ) -> ClarificationRecord | None: ...
    def list_clarifications(
        self, stage_rollout_ids: tuple[int, ...]
    ) -> tuple[ClarificationRecord, ...]: ...
    def open_clarification(
        self,
        snapshot: RuntimeSnapshot,
        revision: int,
        *,
        request_id: str,
        payload: dict,
        context: ActorContext,
        result: dict,
        route: SessionRoute,
    ) -> dict: ...
    def record_clarification_result(
        self,
        *,
        stage_rollout_id: int,
        clarification_ref: str,
        payload: dict,
        context: ActorContext,
    ) -> ClarificationRecord: ...
    def close_clarification(
        self,
        snapshot: RuntimeSnapshot,
        revision: int,
        *,
        clarification_ref: str,
        message_id: str,
        route: SessionRoute,
        request_id: str,
        payload: dict,
        context: ActorContext,
        result: dict,
    ) -> dict: ...


@dataclass(frozen=True)
class ExecutionIdentity:
    bot_id: str
    owner_id: str
    lifecycle_stage: str


@runtime_checkable
class RolloutIdentityPort(Protocol):
    def resolve(
        self, candidate: AgentRef, context: ActorContext
    ) -> ExecutionIdentity: ...


@runtime_checkable
class RolloutEvidencePort(Protocol):
    def require(self, acceptance_ref: str) -> None: ...
    async def verify(
        self,
        acceptance_ref: str,
        route: SessionRoute,
        conditions: tuple[str, ...],
        artifacts: list[Artifact],
        acceptances: list[AcceptanceResult],
        context: ActorContext,
    ) -> None: ...
