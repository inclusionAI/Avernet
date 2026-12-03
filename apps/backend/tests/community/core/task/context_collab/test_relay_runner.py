"""RelayRunner lifecycle, idempotency, lease and termination contracts."""

from datetime import datetime, timedelta, timezone

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_profile import (
    BatonState,
    RelayAgentQuery,
    RelayConfig,
    RelayRunnerState,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_runner import (
    AllowAllRelayAuthorization,
    InMemoryRelayBatonRepository,
    RelayCandidate,
    RelayRunnerService,
)


class Clock:
    def __init__(self) -> None:
        self.now_value = datetime(2026, 12, 3, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.now_value

    def advance(self, seconds: int) -> None:
        self.now_value += timedelta(seconds=seconds)


class Query:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def query(self, *, gap_analysis, query, exclude_agent_ids):
        self.calls.append(
            {
                "gap_analysis": gap_analysis,
                "query": query,
                "exclude": exclude_agent_ids,
            }
        )
        agents = (AgentRef("bot", "a"), AgentRef("bot", "b"), AgentRef("bot", "c"))
        return tuple(
            RelayCandidate(agent, 1.0 - index * 0.1)
            for index, agent in enumerate(agents)
            if agent.agent_id not in exclude_agent_ids
        )


class Events:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict]] = []

    def emit(self, event_type: str, payload: dict) -> None:
        self.items.append((event_type, payload))


def _service():
    clock, query, events = Clock(), Query(), Events()
    repo = InMemoryRelayBatonRepository()
    return (
        RelayRunnerService(
            repo,
            query,
            clock=clock,
            events=events,
            authorization=AllowAllRelayAuthorization(),
        ),
        clock,
        query,
        events,
    )


def _initiate(service: RelayRunnerService, *, max_legs: int = 5, **kwargs):
    return service.initiate(
        operation_id="op-initiate",
        relay_binding_ref="relay-binding-1",
        task_ref="task-1",
        goal="implement the module",
        config=RelayConfig(max_legs=max_legs, **kwargs),
    ).runner


def test_full_relay_lifecycle_propagates_baton_context() -> None:
    service, clock, query, events = _service()
    runner = _initiate(service)
    assert runner.state is RelayRunnerState.INITIATING
    assert runner.baton.state is BatonState.READY
    assert runner.baton.current_holder == AgentRef("bot", "a")

    runner = service.accept_baton(
        operation_id="op-accept-1",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    assert runner.state is RelayRunnerState.RUNNING
    assert runner.baton.state is BatonState.RUNNING

    runner = service.complete_leg(
        operation_id="op-leg-1",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="analysis complete",
        gap_analysis="backend implementation missing",
        suggestion="use the backend agent",
        artifact_refs=("artifact-1",),
    ).runner
    assert runner.baton.state is BatonState.HANDING_OFF
    assert runner.baton.carried_context.gap_analysis == "backend implementation missing"
    assert runner.baton.carried_context.key_artifacts == ("artifact-1",)
    assert (
        runner.baton.carried_context.handoff_history[0].summary == "analysis complete"
    )

    queried = service.query_next(operation_id="op-query-1", runner_id=runner.runner_id)
    assert [candidate.agent.agent_id for candidate in queried.candidates] == ["b", "c"]
    assert query.calls[-1]["exclude"] == ("a",)

    runner = service.handoff(
        operation_id="op-handoff-1",
        runner_id=runner.runner_id,
        from_agent=AgentRef("bot", "a"),
        query_id=queried.query_id,
        next_agent=AgentRef("bot", "b"),
        reason="backend gap belongs to b",
        context_snapshot_ref="snapshot-1",
    ).runner
    assert runner.baton.sequence == 2
    assert runner.baton.state is BatonState.READY
    assert runner.baton.current_holder == AgentRef("bot", "b")
    assert runner.baton.handoff_log[-1].to_agent == AgentRef("bot", "b")

    runner = service.accept_baton(
        operation_id="op-accept-2",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "b"),
    ).runner
    assert runner.baton.handoff_log[-1].state.value == "ACCEPTED"

    runner = service.declare_complete(
        operation_id="op-complete",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "b"),
        summary="goal reached",
        artifact_refs=("artifact-2",),
    ).runner
    assert runner.state is RelayRunnerState.COMPLETED
    assert runner.baton.state is BatonState.COMPLETED
    assert len(runner.legs) == 2

    assert [event for event, _ in events.items] == [
        "RelayInitiated",
        "BatonAccepted",
        "LegCompleted",
        "NextAgentQueried",
        "BatonHandedOff",
        "BatonAccepted",
        "RelayCompleted",
    ]


def test_duplicate_operation_is_idempotent_and_emits_once() -> None:
    service, _, _, events = _service()
    runner = _initiate(service)
    first = service.accept_baton(
        operation_id="op-accept", runner_id=runner.runner_id, agent=AgentRef("bot", "a")
    )
    second = service.accept_baton(
        operation_id="op-accept", runner_id=runner.runner_id, agent=AgentRef("bot", "a")
    )
    assert second.replayed is True
    assert second.runner.revision == first.runner.revision
    assert [event for event, _ in events.items].count("BatonAccepted") == 1


def test_handoff_requires_the_latest_query_and_an_eligible_agent() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="op-a", runner_id=runner.runner_id, agent=AgentRef("bot", "a")
    ).runner
    runner = service.complete_leg(
        operation_id="op-c",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    with pytest.raises(ContextCollabValidationError, match="latest"):
        service.handoff(
            operation_id="op-h-bad-query",
            runner_id=runner.runner_id,
            from_agent=AgentRef("bot", "a"),
            query_id="not-a-query",
            next_agent=AgentRef("bot", "b"),
            reason="reason",
            context_snapshot_ref="snapshot",
        )
    with pytest.raises(ContextCollabValidationError, match="not returned"):
        service.handoff(
            operation_id="op-h-bad-agent",
            runner_id=runner.runner_id,
            from_agent=AgentRef("bot", "a"),
            query_id=queried.query_id,
            next_agent=AgentRef("bot", "z"),
            reason="reason",
            context_snapshot_ref="snapshot",
        )
    with pytest.raises(ContextCollabValidationError, match="holder"):
        service.handoff(
            operation_id="op-h-bad-actor",
            runner_id=runner.runner_id,
            from_agent=AgentRef("bot", "c"),
            query_id=queried.query_id,
            next_agent=AgentRef("bot", "b"),
            reason="reason",
            context_snapshot_ref="snapshot",
        )


def test_decline_returns_to_handing_off_for_requery() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="op-a", runner_id=runner.runner_id, agent=AgentRef("bot", "a")
    ).runner
    runner = service.complete_leg(
        operation_id="op-c",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    runner = service.handoff(
        operation_id="op-h",
        runner_id=runner.runner_id,
        from_agent=AgentRef("bot", "a"),
        query_id=queried.query_id,
        next_agent=AgentRef("bot", "b"),
        reason="reason",
        context_snapshot_ref="snapshot",
    ).runner
    runner = service.decline(
        operation_id="op-d",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "b"),
        reason="wrong capability",
    ).runner
    assert runner.baton.state is BatonState.HANDING_OFF
    assert runner.baton.current_holder is None
    assert runner.baton.handoff_log[-1].state.value == "DECLINED"


def test_expired_lease_requires_explicit_recovery() -> None:
    service, clock, _, _ = _service()
    runner = _initiate(service, leg_timeout_secs=60, deadline_secs=3600)
    runner = service.accept_baton(
        operation_id="op-a", runner_id=runner.runner_id, agent=AgentRef("bot", "a")
    ).runner
    clock.advance(61)
    with pytest.raises(ContextCollabValidationError, match="lease expired"):
        service.complete_leg(
            operation_id="op-c",
            runner_id=runner.runner_id,
            agent=AgentRef("bot", "a"),
            summary="late",
            gap_analysis="late",
        )
    runner = service.expire_leg(operation_id="op-e", runner_id=runner.runner_id).runner
    assert runner.baton.state is BatonState.HANDING_OFF
    assert runner.legs[-1].state.value == "TIMED_OUT"


def test_max_legs_blocks_another_handoff() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service, max_legs=1)
    runner = service.accept_baton(
        operation_id="op-a", runner_id=runner.runner_id, agent=AgentRef("bot", "a")
    ).runner
    runner = service.complete_leg(
        operation_id="op-c",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    with pytest.raises(ContextCollabValidationError, match="max_legs"):
        service.handoff(
            operation_id="op-h",
            runner_id=runner.runner_id,
            from_agent=AgentRef("bot", "a"),
            query_id=queried.query_id,
            next_agent=AgentRef("bot", "b"),
            reason="reason",
            context_snapshot_ref="snapshot",
        )


def test_terminate_and_deadline_are_terminal() -> None:
    service, clock, _, events = _service()
    runner = _initiate(
        service, deadline_secs=10, leg_timeout_secs=10, auto_terminate_on_idle_secs=10
    )
    runner = service.terminate(
        operation_id="op-stop", runner_id=runner.runner_id, reason="human stop"
    ).runner
    assert runner.state is RelayRunnerState.CANCELLED
    assert runner.baton.state is BatonState.CANCELLED

    other = service.initiate(
        operation_id="op-initiate-2",
        relay_binding_ref="relay-binding-2",
        task_ref="task-2",
        goal="another",
        config=RelayConfig(
            deadline_secs=10,
            leg_timeout_secs=10,
            auto_terminate_on_idle_secs=10,
        ),
    ).runner
    clock.advance(11)
    with pytest.raises(ContextCollabValidationError, match="deadline"):
        service.accept_baton(
            operation_id="op-late",
            runner_id=other.runner_id,
            agent=AgentRef("bot", "a"),
        )
    failed = service.describe(other.runner_id)
    assert failed.state is RelayRunnerState.FAILED
    assert "RelayCancelled" in [event for event, _ in events.items]


def test_repository_rejects_stale_revision() -> None:
    class StaleRepo(InMemoryRelayBatonRepository):
        def save(self, runner, *, expected_revision):
            raise ContextCollabVersionConflict("stale")

    service = RelayRunnerService(
        StaleRepo(),
        Query(),
        clock=Clock(),
        authorization=AllowAllRelayAuthorization(),
    )
    with pytest.raises(ContextCollabVersionConflict):
        service.initiate(
            operation_id="op-initiate",
            relay_binding_ref="rb",
            task_ref="t",
            goal="goal",
            config=RelayConfig(),
        )


def test_initiate_is_idempotent_for_the_same_operation() -> None:
    service, _, _, events = _service()
    first = service.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(),
        first_agent=AgentRef("bot", "a"),
    )
    second = service.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(),
        first_agent=AgentRef("bot", "a"),
    )
    assert second.replayed is True
    assert second.runner.runner_id == first.runner.runner_id
    assert [event for event, _ in events.items].count("RelayInitiated") == 1


def test_operation_id_cannot_be_reused_for_a_different_operation() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="shared-op",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    with pytest.raises(ContextCollabValidationError, match="different relay operation"):
        service.complete_leg(
            operation_id="shared-op",
            runner_id=runner.runner_id,
            agent=AgentRef("bot", "a"),
            summary="summary",
            gap_analysis="gap",
        )


def test_deny_all_authorization_fails_closed() -> None:
    clock = Clock()
    service = RelayRunnerService(InMemoryRelayBatonRepository(), Query(), clock=clock)
    with pytest.raises(
        ContextCollabValidationError, match="authorization is not configured"
    ):
        service.initiate(
            operation_id="op-init",
            relay_binding_ref="rb",
            task_ref="task",
            goal="goal",
            config=RelayConfig(),
            first_agent=AgentRef("bot", "a"),
        )


def test_repeated_empty_query_stays_in_awaiting_next() -> None:
    class EmptyQuery:
        def query(self, **kwargs):
            return ()

    service = RelayRunnerService(
        InMemoryRelayBatonRepository(),
        EmptyQuery(),
        clock=Clock(),
        authorization=AllowAllRelayAuthorization(),
    )
    runner = service.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(),
        first_agent=AgentRef("bot", "a"),
    ).runner
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    runner = service.query_next(operation_id="op-q1", runner_id=runner.runner_id).runner
    assert runner.baton.state is BatonState.AWAITING_NEXT
    runner = service.query_next(operation_id="op-q2", runner_id=runner.runner_id).runner
    assert runner.baton.state is BatonState.AWAITING_NEXT


def test_idle_window_fails_an_awaiting_runner() -> None:
    class EmptyQuery:
        def query(self, **kwargs):
            return ()

    clock = Clock()
    service = RelayRunnerService(
        InMemoryRelayBatonRepository(),
        EmptyQuery(),
        clock=clock,
        authorization=AllowAllRelayAuthorization(),
    )
    runner = service.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(
            deadline_secs=100,
            leg_timeout_secs=10,
            auto_terminate_on_idle_secs=10,
        ),
        first_agent=AgentRef("bot", "a"),
    ).runner
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    runner = service.query_next(operation_id="op-q1", runner_id=runner.runner_id).runner
    clock.advance(11)
    runner = service.check_deadlines(
        operation_id="op-idle", runner_id=runner.runner_id
    ).runner
    assert runner.state is RelayRunnerState.FAILED
    assert runner.baton.termination_reason == "relay idle timeout"


def test_deadline_is_enforced_on_decline() -> None:
    service, clock, _, _ = _service()
    runner = _initiate(
        service, deadline_secs=10, leg_timeout_secs=10, auto_terminate_on_idle_secs=10
    )
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    runner = service.handoff(
        operation_id="op-h",
        runner_id=runner.runner_id,
        from_agent=AgentRef("bot", "a"),
        query_id=queried.query_id,
        next_agent=AgentRef("bot", "b"),
        reason="reason",
        context_snapshot_ref="snapshot",
    ).runner
    clock.advance(11)
    with pytest.raises(ContextCollabValidationError, match="deadline"):
        service.decline(
            operation_id="op-d",
            runner_id=runner.runner_id,
            agent=AgentRef("bot", "b"),
            reason="too late",
        )
    assert service.describe(runner.runner_id).state is RelayRunnerState.FAILED


def test_query_results_are_filtered_deduplicated_and_capped() -> None:
    class BadQuery:
        def query(self, **kwargs):
            return (
                RelayCandidate(AgentRef("bot", "a"), 0.99),
                RelayCandidate(AgentRef("bot", "b"), 0.8, "first"),
                RelayCandidate(AgentRef("bot", "b"), 0.7, "duplicate"),
                RelayCandidate(AgentRef("bot", "c"), 0.6),
            )

    service = RelayRunnerService(
        InMemoryRelayBatonRepository(),
        BadQuery(),
        clock=Clock(),
        authorization=AllowAllRelayAuthorization(),
    )
    runner = service.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(initial_agent_query=RelayAgentQuery(max_candidates=1)),
        first_agent=AgentRef("bot", "a"),
    ).runner
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    assert [item.agent.agent_id for item in queried.candidates] == ["b"]


def test_query_replay_preserves_candidate_projection() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    first = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    second = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    assert second.replayed is True
    assert second.candidates == first.candidates
    assert second.candidates[0].reason == first.candidates[0].reason


def test_terminate_cannot_succeed_on_an_unrelated_terminal_runner() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.declare_complete(
        operation_id="op-complete",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
    ).runner
    with pytest.raises(ContextCollabValidationError, match="terminal"):
        service.terminate(
            operation_id="op-stop",
            runner_id=runner.runner_id,
            reason="late stop",
        )


def test_decline_reason_is_persisted_on_the_handoff_record() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    runner = service.handoff(
        operation_id="op-h",
        runner_id=runner.runner_id,
        from_agent=AgentRef("bot", "a"),
        query_id=queried.query_id,
        next_agent=AgentRef("bot", "b"),
        reason="reason",
        context_snapshot_ref="snapshot",
    ).runner
    runner = service.decline(
        operation_id="op-d",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "b"),
        reason="wrong capability",
    ).runner
    assert runner.baton.handoff_log[-1].decline_reason == "wrong capability"


def test_check_deadlines_requires_authorization_and_does_not_mutate_on_denial() -> None:
    class EmptyQuery:
        def query(self, **kwargs):
            return ()

    clock = Clock()
    repo = InMemoryRelayBatonRepository()
    setup = RelayRunnerService(
        repo,
        EmptyQuery(),
        clock=clock,
        authorization=AllowAllRelayAuthorization(),
    )
    runner = setup.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(
            deadline_secs=100,
            leg_timeout_secs=10,
            auto_terminate_on_idle_secs=10,
        ),
        first_agent=AgentRef("bot", "a"),
    ).runner
    runner = setup.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = setup.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    runner = setup.query_next(operation_id="op-q", runner_id=runner.runner_id).runner
    clock.advance(11)
    denied = RelayRunnerService(repo, EmptyQuery(), clock=clock)
    with pytest.raises(
        ContextCollabValidationError, match="authorization is not configured"
    ):
        denied.check_deadlines(operation_id="op-tick", runner_id=runner.runner_id)
    assert repo.load(runner.runner_id).state is RelayRunnerState.RUNNING


def test_query_replay_returns_the_recorded_snapshot_after_handoff() -> None:
    service, _, _, _ = _service()
    runner = _initiate(service)
    runner = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    ).runner
    runner = service.complete_leg(
        operation_id="op-leg",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
        summary="done",
        gap_analysis="next",
    ).runner
    queried = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    service.handoff(
        operation_id="op-h",
        runner_id=runner.runner_id,
        from_agent=AgentRef("bot", "a"),
        query_id=queried.query_id,
        next_agent=AgentRef("bot", "b"),
        reason="reason",
        context_snapshot_ref="snapshot",
    )
    replayed = service.query_next(operation_id="op-q", runner_id=runner.runner_id)
    assert replayed.replayed is True
    assert replayed.query_id == queried.query_id
    assert replayed.candidates == queried.candidates


def test_initiate_sanitizes_initial_candidates() -> None:
    class BadInitialQuery:
        def query(self, **kwargs):
            return (
                RelayCandidate(AgentRef("bot", "a"), 0.9, "first"),
                RelayCandidate(AgentRef("bot", "a"), 0.8, "duplicate"),
                RelayCandidate(AgentRef("bot", "b"), 0.7, "second"),
            )

    service = RelayRunnerService(
        InMemoryRelayBatonRepository(),
        BadInitialQuery(),
        clock=Clock(),
        authorization=AllowAllRelayAuthorization(),
    )
    runner = service.initiate(
        operation_id="op-init",
        relay_binding_ref="rb",
        task_ref="task",
        goal="goal",
        config=RelayConfig(initial_agent_query=RelayAgentQuery(max_candidates=1)),
    ).runner
    assert runner.baton.current_holder == AgentRef("bot", "a")
    assert len(runner.last_query_candidates) == 1
    assert runner.last_query_candidates[0].reason == "first"


def test_deadline_retry_is_idempotent_with_the_same_operation() -> None:
    service, clock, _, _ = _service()
    runner = _initiate(
        service,
        deadline_secs=10,
        leg_timeout_secs=10,
        auto_terminate_on_idle_secs=10,
    )
    clock.advance(11)
    with pytest.raises(ContextCollabValidationError, match="deadline"):
        service.accept_baton(
            operation_id="op-accept",
            runner_id=runner.runner_id,
            agent=AgentRef("bot", "a"),
        )
    replayed = service.accept_baton(
        operation_id="op-accept",
        runner_id=runner.runner_id,
        agent=AgentRef("bot", "a"),
    )
    assert replayed.replayed is True
    assert replayed.runner.state is RelayRunnerState.FAILED
