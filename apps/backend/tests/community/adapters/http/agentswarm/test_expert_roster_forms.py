"""The four-form roster rule: `expert_refs` alongside the three existing forms.

An expert is a roster *source*, not a stored artifact: the entry names a catalog
id and the gateway exports it at submit. These cases pin the wire contract and
the exclusivity rule, and — just as importantly — that the three pre-existing
forms are untouched by the fourth.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from agentclaw.community.adapters.http.agentswarm.schemas import (
    ExpertRefDTO, SubmitRunDTO,
)


def _base(**over):
    body = {"tenant": "teamclaw", "goal": "g"}
    body.update(over)
    return body


def test_expert_refs_only_is_accepted():
    dto = SubmitRunDTO(**_base(expert_refs=[{"expert_id": "reviewer"}]))

    assert len(dto.expert_refs) == 1
    assert dto.expert_refs[0].expert_id == "reviewer"
    assert dto.agents == [] and dto.agent_refs == [] and dto.bot_refs == []


def test_alias_is_optional():
    dto = SubmitRunDTO(**_base(expert_refs=[{"expert_id": "reviewer"}]))
    assert dto.expert_refs[0].alias is None


def test_alias_is_carried():
    dto = SubmitRunDTO(
        **_base(expert_refs=[{"expert_id": "reviewer", "alias": "审阅者"}])
    )
    assert dto.expert_refs[0].alias == "审阅者"


def test_per_agent_parameters_are_carried():
    dto = SubmitRunDTO(**_base(expert_refs=[{
        "expert_id": "reviewer",
        "role": "review",
        "instructions": "be thorough",
        "engine": "openclaw",
        "bot_type": "personal",
    }]))
    ref = dto.expert_refs[0]

    assert (ref.role, ref.instructions, ref.engine, ref.bot_type) == (
        "review", "be thorough", "openclaw", "personal",
    )


def test_unknown_field_is_refused():
    with pytest.raises(ValidationError):
        ExpertRefDTO(expert_id="reviewer", owner_id="someone")


def test_identity_bot_id_is_not_accepted_on_an_expert():
    """An expert has no source Bot, so it has no per-agent identity to name."""
    with pytest.raises(ValidationError):
        ExpertRefDTO(expert_id="reviewer", identity_bot_id="b1")


@pytest.mark.parametrize(
    "other",
    [
        {"agent_refs": [{"definition_id": "d1"}]},
        {"bot_refs": [{"bot_id": "b1", "owner_id": "o1"}]},
    ],
    ids=["definition", "bot"],
)
def test_expert_refs_composes_with_another_reference_form(other):
    """The reference forms are independent roster sources and compose freely."""
    dto = SubmitRunDTO(**_base(expert_refs=[{"expert_id": "reviewer"}], **other))

    assert len(dto.expert_refs) == 1


def test_all_three_reference_forms_are_accepted_together():
    dto = SubmitRunDTO(**_base(
        expert_refs=[{"expert_id": "reviewer"}],
        bot_refs=[{"bot_id": "b1", "owner_id": "o1"}],
        agent_refs=[{"definition_id": "d1"}],
    ))

    assert len(dto.expert_refs) == 1
    assert len(dto.bot_refs) == 1
    assert len(dto.agent_refs) == 1


def test_expert_refs_mixed_with_inline_agents_is_refused():
    """Inline agents stay exclusive with stored-definition references."""
    with pytest.raises(ValidationError):
        SubmitRunDTO(**_base(
            expert_refs=[{"expert_id": "reviewer"}],
            agents=[{"name": "a", "role": "r", "kind": "bot"}],
            agent_refs=[{"definition_id": "d1"}],
        ))


def test_no_roster_is_still_refused():
    with pytest.raises(ValidationError):
        SubmitRunDTO(**_base())


def test_empty_roster_refusal_names_every_form():
    with pytest.raises(ValidationError) as caught:
        SubmitRunDTO(**_base())
    message = str(caught.value)

    for form in ("agents", "agent_refs", "bot_refs", "expert_refs"):
        assert form in message


def test_inline_with_definition_refusal_names_both_forms():
    with pytest.raises(ValidationError) as caught:
        SubmitRunDTO(**_base(
            agents=[{"name": "a", "role": "r", "kind": "bot"}],
            agent_refs=[{"definition_id": "d1"}],
        ))
    message = str(caught.value)

    assert "agents" in message and "agent_refs" in message


def test_the_three_existing_forms_are_unchanged():
    inline = SubmitRunDTO(**_base(agents=[{"name": "a", "role": "r", "kind": "bot"}]))
    refs = SubmitRunDTO(**_base(agent_refs=[{"definition_id": "d1"}]))
    bots = SubmitRunDTO(**_base(bot_refs=[{"bot_id": "b1", "owner_id": "o1"}]))

    assert inline.expert_refs == []
    assert refs.expert_refs == []
    assert bots.expert_refs == []


def test_empty_expert_refs_is_not_a_roster_form():
    """An empty list must not count as "supplied" or every submit would conflict."""
    dto = SubmitRunDTO(**_base(agents=[{"name": "a", "role": "r", "kind": "bot"}],
                               expert_refs=[]))
    assert len(dto.agents) == 1


# The payload shapes published in the user guide (§5, §5.2a). Kept verbatim so
# the documented examples cannot drift from what the schema accepts.

def test_the_documented_single_reference_example_parses():
    dto = SubmitRunDTO(
        tenant="teamclaw", goal="write a greeting",
        agent_refs=[{"definition_id": "7c1e4b9a", "alias": "greeter"}],
    )

    assert dto.agent_refs[0].alias == "greeter"


def test_the_documented_mixed_example_parses():
    dto = SubmitRunDTO(
        tenant="teamclaw", goal="ship the release notes",
        bot_refs=[{"bot_id": "b1", "owner_id": "o1", "alias": "executor"}],
        expert_refs=[{"expert_id": "code-reviewer", "alias": "reviewer"}],
        agent_refs=[{"definition_id": "7c1e4b9a", "alias": "writer"}],
    )

    assert [dto.bot_refs[0].alias, dto.expert_refs[0].alias, dto.agent_refs[0].alias] == [
        "executor", "reviewer", "writer",
    ]


def test_the_documented_expert_only_example_parses():
    dto = SubmitRunDTO(
        tenant="teamclaw", goal="review this PR",
        expert_refs=[{"expert_id": "code-reviewer", "alias": "reviewer"}],
    )

    assert dto.bot_refs == [] and dto.agent_refs == [] and dto.agents == []