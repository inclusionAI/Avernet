"""Goal-only Relay product configuration and durable Profile YAML codec."""

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_profile import (
    get_profile,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_policies import (
    RelayMethodPolicy,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_profile import (
    RelayAgentQuery,
    RelayCompletionCriteria,
    RelayConfig,
)
from agentclaw.community.core.task.context_collab.l6_products.contracts import (
    MethodCompositionTemplate,
    MethodTemplate,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    compile_configuration,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.profile_config_yaml import (
    decode_config,
    encode_config,
)
from agentclaw.community.core.task.context_collab.l6_products.relay_product import (
    RelayProductDefinition,
    compile_relay_profile,
    default_relay_composition,
    is_relay_profile_yaml,
)


def _definition() -> RelayProductDefinition:
    return RelayProductDefinition(
        goal="Implement and verify the user module",
        config=RelayConfig(
            max_legs=6,
            deadline_secs=3600,
            leg_timeout_secs=900,
            auto_terminate_on_idle_secs=1200,
            initial_agent_query=RelayAgentQuery(
                required_capabilities=("code_generation",),
                preferred_agent_tags=("backend",),
            ),
            completion_criteria=RelayCompletionCriteria(
                description="tests pass",
                artifact_patterns=("*.java", "test_report.md"),
            ),
        ),
    )


def test_relay_yaml_roundtrip_has_no_stage_graph() -> None:
    definition = _definition()
    raw = definition.to_yaml()
    assert "mode: relay" in raw
    assert "stages:" not in raw
    assert compile_relay_profile(raw) == definition
    assert is_relay_profile_yaml(raw) is True


def test_workflow_yaml_is_not_misclassified() -> None:
    assert (
        is_relay_profile_yaml(
            "stages:\n  - name: one\n    candidates: [{type: bot, uuid: a}]\n"
            "    depends_on: []\n    acceptance: {condition: done}\n"
        )
        is False
    )


@pytest.mark.parametrize(
    "raw",
    [
        "null",
        "[]",
        "mode: relay\ngoal: x\nunknown: 1\n",
        "mode: workflow\ngoal: x\n",
        "mode: relay\nrelay: {max_legs: 0}\n",
        "mode: relay\ngoal: x\nrelay: {leg_timeout_secs: 99, deadline_secs: 10}\n",
    ],
)
def test_relay_yaml_rejects_unknown_or_invalid_fields(raw: str) -> None:
    with pytest.raises(ContextCollabValidationError):
        compile_relay_profile(raw)


def test_relay_composition_is_relay_only_and_compiles_without_stages() -> None:
    definition = _definition()
    composition = default_relay_composition(definition.config)
    assert composition.optional_methods == ()
    assert composition.relations == ()
    assert composition.required_methods[0].profile == get_profile("Relay", "0.1")
    policy = composition.required_methods[0].policy
    assert isinstance(policy, RelayMethodPolicy)
    specs, compiled_policy = compile_configuration(composition, definition.to_yaml())
    assert specs == ()
    assert compiled_policy is policy


def test_relay_yaml_is_rejected_by_a_workflow_composition() -> None:
    workflow = MethodCompositionTemplate(
        (
            MethodTemplate(
                get_profile("Swarm"),
                # Same shape as the legacy YAML workflow policy; Relay must not
                # silently borrow it.
                None,
            ),
        )
    )
    with pytest.raises(ContextCollabValidationError):
        compile_configuration(workflow, _definition().to_yaml())


def test_relay_profile_config_roundtrips_through_durable_schema() -> None:
    definition = _definition()
    composition = default_relay_composition(definition.config)
    encoded = encode_config(composition, definition.to_yaml())
    assert "schema: context-collab/relay@1" in encoded
    assert "stages:" not in encoded
    decoded_composition, decoded_stages = decode_config(encoded)
    assert decoded_composition == composition
    assert compile_relay_profile(decoded_stages) == definition


def test_relay_config_disagreement_is_rejected() -> None:
    definition = _definition()
    other = RelayConfig(
        max_legs=2, leg_timeout_secs=2, deadline_secs=2, auto_terminate_on_idle_secs=2
    )
    composition = default_relay_composition(other)
    with pytest.raises(ContextCollabValidationError):
        compile_configuration(composition, definition.to_yaml())
