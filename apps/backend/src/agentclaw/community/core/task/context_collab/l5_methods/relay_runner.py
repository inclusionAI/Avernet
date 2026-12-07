"""Transport-free RelayRunner orchestration (ACCS-306 local extension).

The runner owns the Baton lifecycle and idempotent operations.  It deliberately
depends on narrow ports rather than SQL, HTTP or ProductProfile services:

* ``RelayBatonRepository`` durably stores the aggregate with optimistic revision
  fencing;
* ``RelayNextAgentQueryPort`` is the side-effect-free L2 search/recommendation
  seam used to discover candidate next holders;
* ``RelayEventSink`` records the auditable profile events.

No port can grant authorization.  Handoff validates that the chosen agent came
from a real preceding query and that the acting agent is the current holder.
Deployments must install an authorized repository and query adapter; the
in-memory repository in this module is a reference/test implementation only.
"""

from __future__ import annotations

import json
from hashlib import sha256
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import uuid4

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError,
    ContextCollabValidationError,
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_profile import (
    Baton,
    BatonState,
    CarriedContext,
    HandoffRecord,
    HandoffState,
    HandoffSummary,
    RelayAgentQuery,
    RelayCandidate,
    RelayConfig,
    RelayLeg,
    RelayLegState,
    RelayOperationRecord,
    RelayRunner,
    RelayRunnerState,
    baton_to,
    runner_to,
)

MAX_ID_LENGTH = 256


def _operation_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContextCollabValidationError("operation_id must be a non-empty string")
    if len(value) > MAX_ID_LENGTH:
        raise ContextCollabValidationError(
            f"operation_id exceeds {MAX_ID_LENGTH} characters"
        )
    return value


def _agent(value: object, owner: str) -> AgentRef:
    if not isinstance(value, AgentRef):
        raise ContextCollabValidationError(f"{owner} must be an AgentRef")
    return value


@dataclass(frozen=True)
class RelayOperationResult:
    runner: RelayRunner
    replayed: bool = False
    query_id: str = ""
    candidates: tuple[RelayCandidate, ...] = ()


class RelayBatonRepository(Protocol):
    """Durable aggregate store with optimistic concurrency control."""

    def load(self, runner_id: str) -> RelayRunner | None: ...

    def find_by_operation(self, operation_id: str) -> RelayRunner | None:
        """Return the runner owning an idempotency operation, if any."""
        ...

    def save(self, runner: RelayRunner, *, expected_revision: int) -> RelayRunner:
        """Persist ``runner`` iff the stored revision equals ``expected_revision``."""
        ...


class RelayNextAgentQueryPort(Protocol):
    """L2 query/match seam.  Must be side-effect free."""

    def query(
        self,
        *,
        gap_analysis: str,
        query: RelayAgentQuery,
        exclude_agent_ids: tuple[str, ...],
    ) -> tuple[RelayCandidate, ...]: ...


class RelayClock(Protocol):
    def now(self) -> datetime: ...


class RelayIdFactory(Protocol):
    def new_id(self, prefix: str) -> str: ...


class RelayEventSink(Protocol):
    def emit(self, event_type: str, payload: dict) -> None: ...


class RelayAuthorizationPort(Protocol):
    """Mandatory G1 seam for actor/holder authorization.

    The host must verify that the authenticated caller is ``agent`` (or a
    trusted system actor when ``agent`` is None).  A missing port fails closed.
    """

    def require(
        self, operation: str, *, runner: RelayRunner, agent: AgentRef | None
    ) -> None: ...


class DenyAllRelayAuthorization:
    def require(
        self, operation: str, *, runner: RelayRunner, agent: AgentRef | None
    ) -> None:
        raise ContextCollabValidationError(
            "relay authorization is not configured; refusing a state-changing operation"
        )


class AllowAllRelayAuthorization:
    """Test/reference authorizer; production must validate the real caller."""

    def require(
        self, operation: str, *, runner: RelayRunner, agent: AgentRef | None
    ) -> None:
        return None


class SystemRelayClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class UuidRelayIdFactory:
    def new_id(self, prefix: str) -> str:
        if not isinstance(prefix, str) or not prefix.strip():
            raise ContextCollabValidationError("id prefix must be non-empty")
        return f"{prefix}-{uuid4().hex}"


class NullRelayEventSink:
    def emit(self, event_type: str, payload: dict) -> None:
        return None


class InMemoryRelayBatonRepository:
    """Reference repository for tests.  Hosts must install a durable adapter."""

    def __init__(self) -> None:
        self._rows: dict[str, RelayRunner] = {}
        self._operations: dict[str, str] = {}

    def load(self, runner_id: str) -> RelayRunner | None:
        return self._rows.get(runner_id)

    def save(self, runner: RelayRunner, *, expected_revision: int) -> RelayRunner:
        current = self._rows.get(runner.runner_id)
        current_revision = current.revision if current is not None else 0
        if current_revision != expected_revision:
            raise ContextCollabVersionConflict(
                "relay runner revision changed; reload before retrying"
            )
        self._rows[runner.runner_id] = runner
        for record in runner.operations:
            self._operations[record.operation_id] = runner.runner_id
        return runner

    def find_by_operation(self, operation_id: str) -> RelayRunner | None:
        runner_id = self._operations.get(operation_id)
        return None if runner_id is None else self._rows.get(runner_id)


class RelayRunnerService:
    """Owns Initiate/Accept/Complete/Query/Handoff/Declare/Terminate semantics."""

    def __init__(
        self,
        repository: RelayBatonRepository,
        query_port: RelayNextAgentQueryPort,
        *,
        clock: RelayClock | None = None,
        ids: RelayIdFactory | None = None,
        events: RelayEventSink | None = None,
        authorization: RelayAuthorizationPort | None = None,
    ) -> None:
        self._repository = repository
        self._query_port = query_port
        self._clock = clock or SystemRelayClock()
        self._ids = ids or UuidRelayIdFactory()
        self._events = events or NullRelayEventSink()
        self._authorization = authorization or DenyAllRelayAuthorization()

    # -- read ---------------------------------------------------------------

    def describe(self, runner_id: str) -> RelayRunner:
        runner = self._repository.load(runner_id)
        if runner is None:
            raise ContextCollabNotFoundError("relay runner not found")
        return runner

    # -- lifecycle ----------------------------------------------------------

    def initiate(
        self,
        *,
        operation_id: str,
        relay_binding_ref: str,
        task_ref: str,
        goal: str,
        config: RelayConfig,
        first_agent: AgentRef | None = None,
    ) -> RelayOperationResult:
        operation_id = _operation_id(operation_id)
        if not isinstance(config, RelayConfig):
            raise ContextCollabValidationError("config must be a RelayConfig")
        if not isinstance(relay_binding_ref, str) or not relay_binding_ref.strip():
            raise ContextCollabValidationError("relay_binding_ref must be non-empty")
        if not isinstance(task_ref, str) or not task_ref.strip():
            raise ContextCollabValidationError("task_ref must be non-empty")
        if not isinstance(goal, str) or not goal.strip():
            raise ContextCollabValidationError("goal must be non-empty")
        if first_agent is not None:
            first_agent = _agent(first_agent, "first_agent")

        digest = self._digest(
            "initiate",
            relay_binding_ref=relay_binding_ref,
            task_ref=task_ref,
            goal=goal,
            config=repr(config),
            first_agent=None if first_agent is None else first_agent.to_dict(),
        )
        finder = getattr(self._repository, "find_by_operation", None)
        if finder is not None:
            existing = finder(operation_id)
            if existing is not None:
                replayed = self._replay(operation_id, existing, "initiate", digest)
                if replayed is not None:
                    return RelayOperationResult(
                        runner=existing,
                        replayed=True,
                        candidates=existing.last_query_candidates,
                    )

        now = self._now()
        candidates: tuple[RelayCandidate, ...] = ()
        if first_agent is None:
            raw_candidates = self._query_port.query(
                gap_analysis=goal,
                query=config.initial_agent_query,
                exclude_agent_ids=(),
            )
            candidates = self._sanitize_candidates(
                raw_candidates, excluded=(), query=config.initial_agent_query
            )
            if not candidates:
                if config.initial_agent_query.allow_fallback:
                    raise ContextCollabValidationError(
                        "no initial relay agent is available"
                    )
                raise ContextCollabValidationError(
                    "no initial relay agent matched the required capabilities"
                )
            first_agent = candidates[0].agent
        baton = Baton(
            baton_id=self._ids.new_id("baton"),
            relay_binding_ref=relay_binding_ref,
            task_ref=task_ref,
            sequence=1,
            carried_context=CarriedContext(summary=goal, gap_analysis=goal),
            current_holder=first_agent,
            accepted_at=None,
            lease_until=None,
            handoff_log=(),
            state=BatonState.READY,
            max_legs=config.max_legs,
            deadline=now + timedelta(seconds=config.deadline_secs),
            leg_timeout_secs=config.leg_timeout_secs,
            auto_terminate_on_idle_secs=config.auto_terminate_on_idle_secs,
            agent_query=config.initial_agent_query,
            completion_criteria=config.completion_criteria,
        )
        runner = RelayRunner(
            runner_id=self._ids.new_id("relay-runner"),
            relay_binding_ref=relay_binding_ref,
            task_ref=task_ref,
            baton=baton,
            state=RelayRunnerState.INITIATING,
            created_at=now,
            revision=0,
            last_query_at=now if candidates else None,
            last_query_candidates=candidates,
        )
        self._authorization.require("relay.runner.initiate", runner=runner, agent=None)
        saved = self._commit(runner, operation_id, "initiate", digest)
        self._emit(
            "RelayInitiated",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "task_ref": saved.task_ref,
                "initial_agent": first_agent.to_dict(),
            },
        )
        return RelayOperationResult(runner=saved, candidates=candidates)

    def accept_baton(
        self,
        *,
        operation_id: str,
        runner_id: str,
        agent: AgentRef,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        agent = _agent(agent, "agent")
        digest = self._digest(
            "accept_baton", runner_id=runner_id, agent=agent.to_dict()
        )
        replayed = self._replay(operation_id, runner, "accept_baton", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        self._authorization.require("relay.baton.accept", runner=runner, agent=agent)
        self._ensure_not_expired(runner, operation_id, "accept_baton", digest)
        baton = runner.baton
        if baton.state is not BatonState.READY:
            raise ContextCollabValidationError(
                f"baton is not READY (state={baton.state.value})"
            )
        if baton.current_holder != agent:
            raise ContextCollabValidationError(
                "only the assigned holder can accept this baton"
            )
        now = self._now()
        handoff_log = baton.handoff_log
        if handoff_log and handoff_log[-1].state is HandoffState.PROPOSED:
            handoff_log = handoff_log[:-1] + (handoff_log[-1].accept(now),)
        accepted = baton_to(
            baton,
            BatonState.RUNNING,
            accepted_at=now,
            lease_until=now + timedelta(seconds=self._leg_timeout(runner)),
            handoff_log=handoff_log,
        )
        state = (
            runner_to(runner, RelayRunnerState.RUNNING)
            if runner.state is RelayRunnerState.INITIATING
            else runner
        )
        saved = self._commit(
            replace(state, baton=accepted),
            operation_id,
            "accept_baton",
            digest,
            runner,
        )
        self._emit(
            "BatonAccepted",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "sequence": saved.baton.sequence,
                "agent": agent.to_dict(),
            },
        )
        return RelayOperationResult(runner=saved)

    def complete_leg(
        self,
        *,
        operation_id: str,
        runner_id: str,
        agent: AgentRef,
        summary: str,
        gap_analysis: str,
        suggestion: str = "",
        artifact_refs: tuple[str, ...] = (),
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        agent = _agent(agent, "agent")
        digest = self._digest(
            "complete_leg",
            runner_id=runner_id,
            agent=agent.to_dict(),
            summary=summary,
            gap_analysis=gap_analysis,
            suggestion=suggestion,
            artifact_refs=list(artifact_refs),
        )
        replayed = self._replay(operation_id, runner, "complete_leg", digest)
        if replayed is not None:
            return replayed
        self._authorization.require("relay.leg.complete", runner=runner, agent=agent)
        self._ensure_running_holder(
            runner,
            agent,
            operation_id=operation_id,
            kind="complete_leg",
            digest=digest,
            require_lease=True,
        )
        baton = runner.baton
        now = self._now()
        leg = RelayLeg(
            sequence=baton.sequence,
            agent=agent,
            summary=summary,
            gap_analysis=gap_analysis,
            suggestion=suggestion,
            artifact_refs=artifact_refs,
            started_at=baton.accepted_at or now,
            completed_at=now,
            state=RelayLegState.COMPLETED,
        )
        carried = CarriedContext(
            summary=summary,
            gap_analysis=gap_analysis,
            suggestion=suggestion,
            key_artifacts=artifact_refs,
            handoff_history=baton.carried_context.handoff_history
            + (
                HandoffSummary(
                    sequence=baton.sequence,
                    agent=agent,
                    summary=summary,
                ),
            ),
        )
        handing = baton_to(
            baton,
            BatonState.HANDING_OFF,
            carried_context=carried,
            lease_until=None,
        )
        saved = self._commit(
            replace(runner, baton=handing, legs=runner.legs + (leg,)),
            operation_id,
            "complete_leg",
            digest,
            runner,
        )
        self._emit(
            "LegCompleted",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "sequence": leg.sequence,
                "agent": agent.to_dict(),
                "summary_chars": len(summary),
                "gap_analysis_chars": len(gap_analysis),
                "artifact_count": len(artifact_refs),
            },
        )
        return RelayOperationResult(runner=saved)

    def query_next(
        self,
        *,
        operation_id: str,
        runner_id: str,
        gap_analysis: str | None = None,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        digest = self._digest(
            "query_next", runner_id=runner_id, gap_analysis=gap_analysis
        )
        replayed = self._replay(operation_id, runner, "query_next", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        self._authorization.require(
            "relay.next.query", runner=runner, agent=runner.baton.current_holder
        )
        self._ensure_not_expired(runner, operation_id, "query_next", digest)
        baton = runner.baton
        if baton.state not in {BatonState.HANDING_OFF, BatonState.AWAITING_NEXT}:
            raise ContextCollabValidationError(
                "query_next requires HANDING_OFF or AWAITING_NEXT"
            )
        gap = (
            baton.carried_context.gap_analysis if gap_analysis is None else gap_analysis
        )
        if not isinstance(gap, str) or not gap.strip():
            raise ContextCollabValidationError(
                "query_next requires a non-empty gap analysis"
            )
        excluded = tuple(
            dict.fromkeys(
                [leg.agent.agent_id for leg in runner.legs]
                + [
                    agent.agent_id
                    for record in runner.baton.handoff_log
                    for agent in (record.from_agent, record.to_agent)
                    if agent is not None
                ]
                + (
                    [baton.current_holder.agent_id]
                    if baton.current_holder is not None
                    else []
                )
            )
        )
        raw_candidates = self._query_port.query(
            gap_analysis=gap,
            query=baton.agent_query,
            exclude_agent_ids=excluded,
        )
        candidates = self._sanitize_candidates(
            raw_candidates, excluded=excluded, query=baton.agent_query
        )
        if not candidates:
            awaiting = (
                baton
                if baton.state is BatonState.AWAITING_NEXT
                else baton_to(baton, BatonState.AWAITING_NEXT)
            )
            saved = self._commit(
                replace(
                    runner,
                    baton=awaiting,
                    last_query_id="",
                    last_query_candidates=(),
                    last_query_at=self._now(),
                ),
                operation_id,
                "query_next",
                digest,
                runner,
                result_query_id="",
                result_candidates=(),
            )
            self._emit(
                "NextAgentQueried",
                {
                    "runner_id": saved.runner_id,
                    "baton_id": saved.baton.baton_id,
                    "candidate_count": 0,
                },
            )
            return RelayOperationResult(runner=saved)

        query_id = self._ids.new_id("relay-query")
        if baton.state is BatonState.AWAITING_NEXT:
            runner = replace(runner, baton=baton_to(baton, BatonState.HANDING_OFF))
        saved = self._commit(
            replace(
                runner,
                last_query_id=query_id,
                last_query_candidates=candidates,
                last_query_at=self._now(),
            ),
            operation_id,
            "query_next",
            digest,
            runner,
            result_query_id=query_id,
            result_candidates=candidates,
        )
        self._emit(
            "NextAgentQueried",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "query_ref": query_id,
                "candidate_count": len(candidates),
            },
        )
        return RelayOperationResult(
            runner=saved, query_id=query_id, candidates=candidates
        )

    def handoff(
        self,
        *,
        operation_id: str,
        runner_id: str,
        from_agent: AgentRef | None,
        query_id: str,
        next_agent: AgentRef,
        reason: str,
        context_snapshot_ref: str,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        digest = self._digest(
            "handoff",
            runner_id=runner_id,
            from_agent=None if from_agent is None else from_agent.to_dict(),
            query_id=query_id,
            next_agent=next_agent.to_dict()
            if isinstance(next_agent, AgentRef)
            else None,
            reason=reason,
            context_snapshot_ref=context_snapshot_ref,
        )
        replayed = self._replay(operation_id, runner, "handoff", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        self._ensure_not_expired(runner, operation_id, "handoff", digest)
        baton = runner.baton
        if baton.state is not BatonState.HANDING_OFF:
            raise ContextCollabValidationError(
                f"handoff requires HANDING_OFF (state={baton.state.value})"
            )
        if not isinstance(query_id, str) or not query_id.strip():
            raise ContextCollabValidationError("handoff requires a query_id")
        if query_id != runner.last_query_id:
            raise ContextCollabValidationError(
                "handoff must reference the latest side-effect-free query"
            )
        next_agent = _agent(next_agent, "next_agent")
        if next_agent not in {
            candidate.agent for candidate in runner.last_query_candidates
        }:
            raise ContextCollabValidationError(
                "next_agent was not returned by the latest query"
            )
        if from_agent is not None:
            from_agent = _agent(from_agent, "from_agent")
            if baton.current_holder != from_agent:
                raise ContextCollabValidationError(
                    "handoff must be performed by the current baton holder"
                )
        elif baton.current_holder is not None:
            raise ContextCollabValidationError(
                "handoff must name the current baton holder"
            )
        else:
            if not runner.legs:
                raise ContextCollabValidationError(
                    "handoff without a holder requires a prior leg"
                )
            from_agent = runner.legs[-1].agent
        self._authorization.require(
            "relay.baton.handoff", runner=runner, agent=from_agent
        )
        next_sequence = baton.sequence + 1
        if next_sequence > baton.max_legs:
            raise ContextCollabValidationError(
                f"relay reached max_legs={baton.max_legs}"
            )
        now = self._now()
        record = HandoffRecord(
            handoff_id=self._ids.new_id("handoff"),
            from_agent=from_agent,
            to_agent=next_agent,
            from_sequence=baton.sequence,
            to_sequence=next_sequence,
            reason=reason,
            context_snapshot_ref=context_snapshot_ref,
            handed_off_at=now,
        )
        ready = baton_to(
            baton,
            BatonState.READY,
            sequence=next_sequence,
            current_holder=next_agent,
            accepted_at=None,
            lease_until=None,
            handoff_log=baton.handoff_log + (record,),
        )
        saved = self._commit(
            replace(
                runner,
                baton=ready,
                last_query_id="",
                last_query_candidates=(),
                last_query_at=None,
            ),
            operation_id,
            "handoff",
            digest,
            runner,
        )
        self._emit(
            "BatonHandedOff",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "handoff_id": record.handoff_id,
                "from_agent": from_agent.to_dict(),
                "to_agent": next_agent.to_dict(),
                "from_sequence": record.from_sequence,
                "to_sequence": record.to_sequence,
            },
        )
        return RelayOperationResult(runner=saved)

    def decline(
        self,
        *,
        operation_id: str,
        runner_id: str,
        agent: AgentRef,
        reason: str,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        agent = _agent(agent, "agent")
        digest = self._digest(
            "decline", runner_id=runner_id, agent=agent.to_dict(), reason=reason
        )
        replayed = self._replay(operation_id, runner, "decline", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        self._authorization.require("relay.baton.decline", runner=runner, agent=agent)
        self._ensure_not_expired(runner, operation_id, "decline", digest)
        baton = runner.baton
        if baton.state is not BatonState.READY:
            raise ContextCollabValidationError("decline requires a READY baton")
        if baton.current_holder != agent:
            raise ContextCollabValidationError("only the assigned holder may decline")
        handoff_log = baton.handoff_log
        if not handoff_log or handoff_log[-1].state is not HandoffState.PROPOSED:
            raise ContextCollabValidationError("no proposed handoff to decline")
        if not isinstance(reason, str) or not reason.strip():
            raise ContextCollabValidationError("decline requires a reason")
        declined = handoff_log[:-1] + (handoff_log[-1].decline(reason),)
        handing = baton_to(
            baton,
            BatonState.HANDING_OFF,
            current_holder=None,
            accepted_at=None,
            lease_until=None,
            handoff_log=declined,
        )
        saved = self._commit(
            replace(runner, baton=handing),
            operation_id,
            "decline",
            digest,
            runner,
        )
        self._emit(
            "BatonDeclined",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "agent": agent.to_dict(),
                "reason_chars": len(reason),
            },
        )
        return RelayOperationResult(runner=saved)

    def declare_complete(
        self,
        *,
        operation_id: str,
        runner_id: str,
        agent: AgentRef,
        summary: str,
        artifact_refs: tuple[str, ...] = (),
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        agent = _agent(agent, "agent")
        digest = self._digest(
            "declare_complete",
            runner_id=runner_id,
            agent=agent.to_dict(),
            summary=summary,
            artifact_refs=list(artifact_refs),
        )
        replayed = self._replay(operation_id, runner, "declare_complete", digest)
        if replayed is not None:
            return replayed
        self._authorization.require("relay.runner.complete", runner=runner, agent=agent)
        self._ensure_running_holder(
            runner,
            agent,
            operation_id=operation_id,
            kind="declare_complete",
            digest=digest,
            require_lease=True,
        )
        now = self._now()
        baton = runner.baton
        leg = RelayLeg(
            sequence=baton.sequence,
            agent=agent,
            summary=summary,
            gap_analysis="",
            suggestion="",
            artifact_refs=artifact_refs,
            started_at=baton.accepted_at or now,
            completed_at=now,
            state=RelayLegState.COMPLETED,
        )
        completed_baton = baton_to(
            baton,
            BatonState.COMPLETED,
            current_holder=None,
            lease_until=None,
            termination_reason="completed",
        )
        completed = runner_to(
            runner,
            RelayRunnerState.COMPLETED,
            baton=completed_baton,
            legs=runner.legs + (leg,),
            completed_at=now,
        )
        saved = self._commit(
            completed, operation_id, "declare_complete", digest, runner
        )
        self._emit(
            "RelayCompleted",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "total_legs": len(saved.legs),
                "artifact_count": len(artifact_refs),
            },
        )
        return RelayOperationResult(runner=saved)

    def declare_failed(
        self,
        *,
        operation_id: str,
        runner_id: str,
        agent: AgentRef | None,
        reason: str,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        digest = self._digest(
            "declare_failed",
            runner_id=runner_id,
            agent=None if agent is None else agent.to_dict(),
            reason=reason,
        )
        replayed = self._replay(operation_id, runner, "declare_failed", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        if not isinstance(reason, str) or not reason.strip():
            raise ContextCollabValidationError("declare_failed requires a reason")
        self._authorization.require("relay.runner.fail", runner=runner, agent=agent)
        self._ensure_not_expired(runner, operation_id, "declare_failed", digest)
        baton = runner.baton
        if agent is not None:
            agent = _agent(agent, "agent")
            if baton.current_holder != agent:
                raise ContextCollabValidationError(
                    "only the current holder can declare failure"
                )
        failed_baton = baton_to(
            baton,
            BatonState.FAILED,
            current_holder=None,
            lease_until=None,
            termination_reason=reason,
        )
        failed = runner_to(
            runner,
            RelayRunnerState.FAILED,
            baton=failed_baton,
            completed_at=self._now(),
        )
        saved = self._commit(failed, operation_id, "declare_failed", digest, runner)
        self._emit(
            "RelayFailed",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "failed_at_leg": baton.sequence,
                "reason_chars": len(reason),
            },
        )
        return RelayOperationResult(runner=saved)

    def expire_leg(
        self,
        *,
        operation_id: str,
        runner_id: str,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        digest = self._digest("expire_leg", runner_id=runner_id)
        replayed = self._replay(operation_id, runner, "expire_leg", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        self._authorization.require("relay.leg.recover", runner=runner, agent=None)
        self._ensure_not_expired(runner, operation_id, "expire_leg", digest)
        baton = runner.baton
        if baton.state is not BatonState.RUNNING or baton.lease_until is None:
            raise ContextCollabValidationError("expire_leg requires a leased leg")
        now = self._now()
        if now <= baton.lease_until:
            raise ContextCollabValidationError("the current leg lease has not expired")
        expired_leg = RelayLeg(
            sequence=baton.sequence,
            agent=baton.current_holder,
            summary="leg lease expired",
            gap_analysis="",
            suggestion="",
            artifact_refs=(),
            started_at=baton.accepted_at or now,
            completed_at=now,
            state=RelayLegState.TIMED_OUT,
        )
        handing = baton_to(
            baton,
            BatonState.HANDING_OFF,
            current_holder=None,
            lease_until=None,
        )
        saved = self._commit(
            replace(runner, baton=handing, legs=runner.legs + (expired_leg,)),
            operation_id,
            "expire_leg",
            digest,
            runner,
        )
        self._emit(
            "RelayLegTimedOut",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "sequence": expired_leg.sequence,
            },
        )
        return RelayOperationResult(runner=saved)

    def terminate(
        self,
        *,
        operation_id: str,
        runner_id: str,
        reason: str,
    ) -> RelayOperationResult:
        operation_id, runner = self._load(operation_id, runner_id)
        digest = self._digest("terminate", runner_id=runner_id, reason=reason)
        replayed = self._replay(operation_id, runner, "terminate", digest)
        if replayed is not None:
            return replayed
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        if not isinstance(reason, str) or not reason.strip():
            raise ContextCollabValidationError("terminate requires a reason")
        self._authorization.require("relay.runner.terminate", runner=runner, agent=None)
        cancelled_baton = baton_to(
            runner.baton,
            BatonState.CANCELLED,
            current_holder=None,
            lease_until=None,
            termination_reason=reason,
        )
        cancelled = runner_to(
            runner,
            RelayRunnerState.CANCELLED,
            baton=cancelled_baton,
            completed_at=self._now(),
        )
        saved = self._commit(cancelled, operation_id, "terminate", digest, runner)
        self._emit(
            "RelayCancelled",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "reason_chars": len(reason),
            },
        )
        return RelayOperationResult(runner=saved)

    # -- internal -----------------------------------------------------------

    def _now(self) -> datetime:
        return self._clock.now()

    def _leg_timeout(self, runner: RelayRunner) -> int:
        return runner.baton.leg_timeout_secs

    def _load(self, operation_id: str, runner_id: str) -> tuple[str, RelayRunner]:
        operation_id = _operation_id(operation_id)
        if not isinstance(runner_id, str) or not runner_id.strip():
            raise ContextCollabValidationError("runner_id must be non-empty")
        runner = self._repository.load(runner_id)
        if runner is None:
            raise ContextCollabNotFoundError("relay runner not found")
        return operation_id, runner

    @staticmethod
    def _sanitize_candidates(
        raw_candidates: object,
        *,
        excluded: tuple[str, ...],
        query: RelayAgentQuery,
    ) -> tuple[RelayCandidate, ...]:
        if not isinstance(raw_candidates, tuple) or any(
            not isinstance(item, RelayCandidate) for item in raw_candidates
        ):
            raise ContextCollabValidationError(
                "relay query port returned an invalid candidate collection"
            )
        seen: set[str] = set()
        result: list[RelayCandidate] = []
        for candidate in sorted(
            raw_candidates, key=lambda item: item.score, reverse=True
        ):
            if candidate.agent.agent_id in excluded:
                continue
            if candidate.agent.agent_id in seen:
                continue
            seen.add(candidate.agent.agent_id)
            result.append(candidate)
            if len(result) >= query.max_candidates:
                break
        return tuple(result)

    @staticmethod
    def _digest(kind: str, **fields: object) -> str:
        payload = json.dumps(
            {"kind": kind, "fields": fields},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return sha256(payload.encode("utf-8")).hexdigest()

    def _replay(
        self, operation_id: str, runner: RelayRunner, kind: str, digest: str
    ) -> RelayOperationResult | None:
        for record in runner.operations:
            if record.operation_id != operation_id:
                continue
            if record.kind != kind or record.request_digest != digest:
                raise ContextCollabValidationError(
                    "operation_id was already used for a different relay operation"
                )
            return RelayOperationResult(
                runner=runner,
                replayed=True,
                query_id=record.result_query_id,
                candidates=record.result_candidates,
            )
        return None

    def _ensure_not_expired(
        self, runner: RelayRunner, operation_id: str, kind: str, digest: str
    ) -> None:
        if self._now() > runner.baton.deadline:
            self._fail_runner(
                runner,
                operation_id=operation_id,
                kind=kind,
                digest=digest,
                reason="relay deadline exceeded",
            )
            raise ContextCollabValidationError("relay deadline exceeded")

    def _ensure_running_holder(
        self,
        runner: RelayRunner,
        agent: AgentRef,
        *,
        operation_id: str,
        kind: str,
        digest: str,
        require_lease: bool,
    ) -> None:
        if runner.is_terminal:
            raise ContextCollabValidationError("relay runner is already terminal")
        self._ensure_not_expired(runner, operation_id, kind, digest)
        baton = runner.baton
        if baton.state is not BatonState.RUNNING:
            raise ContextCollabValidationError(
                f"runner is not RUNNING (baton state={baton.state.value})"
            )
        if baton.current_holder != agent:
            raise ContextCollabValidationError(
                "only the current baton holder may perform this operation"
            )
        if require_lease:
            if baton.lease_until is None:
                raise ContextCollabValidationError("running leg has no lease")
            if self._now() > baton.lease_until:
                raise ContextCollabValidationError(
                    "leg lease expired; call expire_leg before continuing"
                )

    def _commit(
        self,
        runner: RelayRunner,
        operation_id: str,
        kind: str,
        digest: str,
        previous: RelayRunner | None = None,
        result_query_id: str = "",
        result_candidates: tuple[RelayCandidate, ...] = (),
    ) -> RelayRunner:
        base = previous or runner
        if operation_id in base.applied_operations:
            return base
        record = RelayOperationRecord(
            operation_id=operation_id,
            kind=kind,
            request_digest=digest,
            result_query_id=result_query_id,
            result_candidates=result_candidates,
        )
        prepared = replace(
            runner,
            revision=base.revision + 1,
            operations=base.operations + (record,),
        )
        return self._repository.save(prepared, expected_revision=base.revision)

    def _fail_runner(
        self,
        runner: RelayRunner,
        *,
        operation_id: str,
        kind: str,
        digest: str,
        reason: str,
    ) -> RelayRunner:
        failed_baton = baton_to(
            runner.baton,
            BatonState.FAILED,
            current_holder=None,
            lease_until=None,
            termination_reason=reason,
        )
        failed = runner_to(
            runner,
            RelayRunnerState.FAILED,
            baton=failed_baton,
            completed_at=self._now(),
        )
        saved = self._commit(failed, operation_id, kind, digest, previous=runner)
        self._emit(
            "RelayFailed",
            {
                "runner_id": saved.runner_id,
                "baton_id": saved.baton.baton_id,
                "failed_at_leg": saved.baton.sequence,
                "reason_chars": len(reason),
            },
        )
        return saved

    def check_deadlines(
        self, *, operation_id: str, runner_id: str
    ) -> RelayOperationResult:
        """Host tick: fail a runner whose deadline or idle window elapsed."""
        operation_id, runner = self._load(operation_id, runner_id)
        replayed = self._replay(
            operation_id,
            runner,
            "check_deadlines",
            self._digest("check_deadlines"),
        )
        if replayed is not None:
            return replayed
        now = self._now()
        if runner.is_terminal:
            return RelayOperationResult(runner=runner, replayed=True)
        self._authorization.require("relay.runner.tick", runner=runner, agent=None)
        if now > runner.baton.deadline:
            return RelayOperationResult(
                runner=self._fail_runner(
                    runner,
                    operation_id=operation_id,
                    kind="check_deadlines",
                    digest=self._digest("check_deadlines"),
                    reason="relay deadline exceeded",
                )
            )
        if (
            runner.baton.state is BatonState.AWAITING_NEXT
            and runner.last_query_at is not None
            and (now - runner.last_query_at).total_seconds()
            >= runner.baton.auto_terminate_on_idle_secs
        ):
            return RelayOperationResult(
                runner=self._fail_runner(
                    runner,
                    operation_id=operation_id,
                    kind="check_deadlines",
                    digest=self._digest("check_deadlines"),
                    reason="relay idle timeout",
                )
            )
        return RelayOperationResult(runner=runner)

    def _emit(self, event_type: str, payload: dict) -> None:
        self._events.emit(event_type, payload)
