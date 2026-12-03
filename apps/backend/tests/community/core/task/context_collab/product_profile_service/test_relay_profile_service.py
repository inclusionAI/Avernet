"""Goal-only Relay Profile creation through the existing durable Profile store."""

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.context_collab.l5_methods.relay_profile import (
    RelayAgentQuery,
    RelayConfig,
)
from agentclaw.community.core.task.context_collab.l6_products.relay_product import (
    compile_relay_profile,
)


@pytest.mark.asyncio
async def test_create_relay_product_profile_persists_goal_without_stages(runtime):
    config = RelayConfig(
        max_legs=4,
        deadline_secs=600,
        leg_timeout_secs=120,
        auto_terminate_on_idle_secs=180,
        initial_agent_query=RelayAgentQuery(required_capabilities=("code_generation",)),
    )
    profile = await runtime.service.create_relay_product_profile(
        "relay-team:v1", "Implement the module", config
    )

    stored = runtime.repository.get_profile_by_name("relay-team:v1")
    assert stored is not None
    assert stored.id == profile.id
    assert stored.composition == profile.composition
    assert [m.profile.method_kind for m in stored.composition.required_methods] == [
        "Relay"
    ]
    definition = compile_relay_profile(stored.stages)
    assert definition.goal == "Implement the module"
    assert definition.config == config


@pytest.mark.asyncio
async def test_relay_profile_name_is_idempotent(runtime):
    first = await runtime.service.create_relay_product_profile(
        "relay-team:v1", "goal one", RelayConfig()
    )
    second = await runtime.service.create_relay_product_profile(
        "relay-team:v1",
        "goal two",
        RelayConfig(
            max_legs=2,
            leg_timeout_secs=2,
            deadline_secs=2,
            auto_terminate_on_idle_secs=2,
        ),
    )
    assert second.id == first.id
    assert compile_relay_profile(second.stages).goal == "goal one"


@pytest.mark.asyncio
async def test_relay_profile_cannot_be_instantiated_until_runtime_adapter_lands(
    runtime,
):
    profile = await runtime.service.create_relay_product_profile(
        "relay-team:v1", "goal", RelayConfig()
    )
    with pytest.raises(ContextCollabValidationError, match="relay execution adapter"):
        await runtime.service.create_product_collet(profile.id, "run it")


@pytest.mark.asyncio
async def test_relay_yaml_is_rejected_by_the_workflow_creation_route(runtime):
    from agentclaw.community.core.task.context_collab.l6_products.relay_product import (
        RelayProductDefinition,
    )

    relay_yaml = RelayProductDefinition("goal", RelayConfig()).to_yaml()
    with pytest.raises(ContextCollabValidationError):
        await runtime.service.create_product_profile("wrong-route", relay_yaml)


@pytest.mark.asyncio
async def test_relay_creation_rejects_an_existing_workflow_name(runtime):
    await runtime.service.create_product_profile("shared-name", runtime.stages)
    with pytest.raises(ContextCollabVersionConflict):
        await runtime.service.create_relay_product_profile(
            "shared-name", "relay goal", RelayConfig()
        )


@pytest.mark.asyncio
async def test_workflow_creation_rejects_an_existing_relay_name(runtime):
    await runtime.service.create_relay_product_profile(
        "relay-name", "relay goal", RelayConfig()
    )
    with pytest.raises(ContextCollabVersionConflict):
        await runtime.service.create_product_profile("relay-name", runtime.stages)


@pytest.mark.asyncio
async def test_relay_profile_configuration_is_immutable(runtime):
    from agentclaw.community.core.task.context_collab.l6_products.relay_product import (
        RelayProductDefinition,
    )

    profile = await runtime.service.create_relay_product_profile(
        "relay-name", "relay goal", RelayConfig()
    )
    changed = RelayProductDefinition("changed goal", RelayConfig(max_legs=2)).to_yaml()
    with pytest.raises(ContextCollabValidationError, match="immutable"):
        await runtime.service.update_product_profile(profile.id, stages=changed)
    stored = runtime.repository.get_profile_by_name("relay-name")
    assert stored is not None
    assert compile_relay_profile(stored.stages).goal == "relay goal"
