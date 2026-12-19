"""The run-level identity source is stamped onto the agents that inherit it.

The service validates a run-level `identity_bot_id` and resolves each bot-kind
agent against its **own** field. Those two only agree if the fallback is copied
onto every agent that has no source of its own — otherwise the value is checked
and discarded, the agent reaches the host with an empty source, applies for its
own passport instead of inheriting the run's, and parks at the human
authorization gate.

That failure is silent at submit and expensive at run time: it surfaced as a
persona creation ending `AUTHORIZATION_EXPIRED` minutes later, which reads like
a consent problem rather than a missing copy. These cases pin the copy.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from agentclaw.community.core.agentswarm.domain.models import AgentKind, AgentSpec
from agentclaw.community.core.agentswarm.service.impl import AgentSwarmService
from agentclaw.community.core.agentswarm.service.protocols import SubmitRunRequest

RUN_SOURCE = "20261110_source"
OWN_SOURCE = "20261110_own_bot"


def _service() -> AgentSwarmService:
    svc = AgentSwarmService.__new__(AgentSwarmService)
    svc._definition_repo = MagicMock()
    return svc


def _req(agents, *, identity_bot_id: str | None = RUN_SOURCE) -> SubmitRunRequest:
    return SubmitRunRequest(
        tenant="teamclaw",
        goal="g",
        agents=tuple(agents),
        owner_id="49912",
        identity_bot_id=identity_bot_id,
    )


def test_an_inline_bot_agent_inherits_the_run_level_source():
    spec = AgentSpec(name="a1", role="worker", kind=AgentKind.BOT)

    roster = _service()._resolve_roster(_req([spec]))

    assert roster.specs[0].identity_bot_id == RUN_SOURCE


def test_an_llm_agent_takes_no_identity_source():
    """An llm agent completes in-process and never holds a passport."""
    spec = AgentSpec(name="a1", role="worker", kind=AgentKind.LLM)

    roster = _service()._resolve_roster(_req([spec]))

    assert roster.specs[0].identity_bot_id == ""


def test_an_agent_with_its_own_source_keeps_it():
    """A bot reference names its own Bot; the run-level value must not win."""
    spec = AgentSpec(
        name="a1", role="worker", kind=AgentKind.BOT, identity_bot_id=OWN_SOURCE,
    )

    roster = _service()._resolve_roster(_req([spec]))

    assert roster.specs[0].identity_bot_id == OWN_SOURCE


def test_a_run_without_a_source_stamps_nothing():
    spec = AgentSpec(name="a1", role="worker", kind=AgentKind.BOT)

    roster = _service()._resolve_roster(_req([spec], identity_bot_id=None))

    assert roster.specs[0].identity_bot_id == ""


def test_a_blank_run_level_source_stamps_nothing():
    spec = AgentSpec(name="a1", role="worker", kind=AgentKind.BOT)

    roster = _service()._resolve_roster(_req([spec], identity_bot_id="   "))

    assert roster.specs[0].identity_bot_id == ""


def test_mixed_roster_stamps_only_the_agents_that_lack_a_source():
    inherited = AgentSpec(name="a1", role="worker", kind=AgentKind.BOT)
    owned = AgentSpec(
        name="a2", role="worker", kind=AgentKind.BOT, identity_bot_id=OWN_SOURCE,
    )

    roster = _service()._resolve_roster(_req([inherited, owned]))
    by_name = {spec.name: spec.identity_bot_id for spec in roster.specs}

    assert by_name == {"a1": RUN_SOURCE, "a2": OWN_SOURCE}


def test_the_stamp_does_not_mutate_the_caller_s_spec():
    """The request is a dataclass the adapter still holds; stamping a copy is
    what keeps a retry from observing a value it never sent."""
    spec = AgentSpec(name="a1", role="worker", kind=AgentKind.BOT)
    req = _req([spec])

    _service()._resolve_roster(req)

    assert req.agents[0].identity_bot_id == ""
    assert spec.identity_bot_id == ""