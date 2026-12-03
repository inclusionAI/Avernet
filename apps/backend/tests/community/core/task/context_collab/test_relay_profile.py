"""ACCS-306 Relay value objects and state-machine contracts."""

from datetime import datetime, timedelta, timezone

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_profile import (
    get_profile,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_profile import (
    BATON_TRANSITIONS,
    Baton,
    BatonState,
    CarriedContext,
    HandoffRecord,
    HandoffState,
    RelayAgentQuery,
    RelayCompletionCriteria,
    RelayConfig,
)


NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def test_relay_profile_is_registered_as_an_extension() -> None:
    profile = get_profile("Relay", "0.1")
    assert profile.method_kind == "Relay"
    assert profile.participation_model == "relay"
    assert profile.primitives_used == (
        "Task",
        "Activity",
        "Query",
        "Message",
        "Artifact",
        "Decision",
    )
    assert "relay.baton.handoff" in profile.capabilities


def test_relay_config_validates_bounds() -> None:
    RelayConfig()
    with pytest.raises(ContextCollabValidationError):
        RelayConfig(max_legs=0)
    with pytest.raises(ContextCollabValidationError):
        RelayConfig(max_legs=101)
    with pytest.raises(ContextCollabValidationError):
        RelayConfig(deadline_secs=100, leg_timeout_secs=101)
    with pytest.raises(ContextCollabValidationError):
        RelayConfig(deadline_secs=100, auto_terminate_on_idle_secs=101)


def test_relay_agent_query_rejects_duplicates_and_bad_limit() -> None:
    with pytest.raises(ContextCollabValidationError):
        RelayAgentQuery(required_capabilities=("code", "code"))
    with pytest.raises(ContextCollabValidationError):
        RelayAgentQuery(max_candidates=0)
    with pytest.raises(ContextCollabValidationError):
        RelayAgentQuery(allow_fallback="yes")  # type: ignore[arg-type]


def test_handoff_record_only_accepts_forward_sequences_and_terminal_transitions() -> (
    None
):
    record = HandoffRecord(
        handoff_id="h-1",
        from_agent=AgentRef("bot", "a"),
        to_agent=AgentRef("bot", "b"),
        from_sequence=1,
        to_sequence=2,
        reason="gap needs backend",
        context_snapshot_ref="ctx-1",
        handed_off_at=NOW,
    )
    accepted = record.accept(NOW + timedelta(seconds=1))
    assert accepted.state is HandoffState.ACCEPTED
    with pytest.raises(ContextCollabValidationError):
        accepted.decline("no longer able to continue")
    with pytest.raises(ContextCollabValidationError):
        HandoffRecord(
            "h-2",
            AgentRef("bot", "a"),
            AgentRef("bot", "b"),
            2,
            2,
            "same leg",
            "ctx",
            NOW,
        )


def test_baton_requires_holder_and_lease_while_running() -> None:
    with pytest.raises(ContextCollabValidationError):
        Baton(
            baton_id="b-1",
            relay_binding_ref="rb",
            task_ref="t",
            sequence=1,
            carried_context=CarriedContext(summary="goal", gap_analysis="gap"),
            current_holder=None,
            accepted_at=NOW,
            lease_until=None,
            handoff_log=(),
            state=BatonState.RUNNING,
            max_legs=5,
            deadline=NOW + timedelta(hours=1),
        )


def test_baton_ready_requires_a_holder() -> None:
    with pytest.raises(ContextCollabValidationError):
        Baton(
            baton_id="b-1",
            relay_binding_ref="rb",
            task_ref="t",
            sequence=1,
            carried_context=CarriedContext(summary="goal", gap_analysis="gap"),
            current_holder=None,
            accepted_at=None,
            lease_until=None,
            handoff_log=(),
            state=BatonState.READY,
            max_legs=5,
            deadline=NOW + timedelta(hours=1),
        )


def test_terminal_baton_states_have_no_outgoing_transitions() -> None:
    for terminal in (BatonState.COMPLETED, BatonState.FAILED, BatonState.CANCELLED):
        assert BATON_TRANSITIONS[terminal] == frozenset()


def test_completion_criteria_requires_a_description() -> None:
    with pytest.raises(ContextCollabValidationError):
        RelayCompletionCriteria(description=" ")
