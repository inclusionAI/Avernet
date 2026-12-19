"""Active name resolution never invents versions or relaxes runtime readiness."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentclaw.community.core.skills_pool.models import (
    MappingVerificationResult,
    MappingProjectionStatus,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from .fixtures import inline, TEST_BINDING
from .host_fixtures import production as production


def test_name_only_bindings_use_current_active_source_and_version(production):
    h = production
    snapshot = h.reader.active_capabilities.return_value
    h.reader.active_capabilities.return_value = SimpleNamespace(
        skills=tuple(
            replace(
                asset,
                git_path="center://different/" + asset.name,
                sc_version_number="2",
            )
            for asset in snapshot.skills
        )
    )
    identity = h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    assert identity.bot_id == "bot-a"
    h.mappings.verify_mappings.assert_awaited_once()


@pytest.mark.parametrize("problem", ["missing", "ambiguous"])
def test_required_skill_name_must_resolve_unambiguously(production, problem):
    h = production
    assets = h.reader.active_capabilities.return_value.skills
    first = assets[0]
    if problem == "missing":
        changed = assets[1:]
    else:
        changed = (
            *assets,
            replace(first, skill_id=999, git_path="center://other/duplicate"),
        )
    h.reader.active_capabilities.return_value = SimpleNamespace(skills=changed)
    with pytest.raises(Invalid, match="unambiguous active"):
        h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    h.mappings.verify_mappings.assert_not_awaited()
    assert not h.providers.sent


def test_active_name_still_requires_converged_runtime_mapping(production):
    h = production
    h.mappings.verify_mappings.return_value = MappingVerificationResult(
        False, MappingProjectionStatus.DEGRADED
    )
    with pytest.raises(Invalid, match="not verified"):
        h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    assert not h.providers.sent


def test_historical_exact_binding_is_still_enforced(production):
    h = production
    binding = h.settings.skills.bindings[0]
    exact = replace(
        binding, skill_version="1", skill_ref="center://test/" + binding.operation
    )
    assert h.candidates.check_skills("bot-a", [exact.to_dict()]).bot_id == "bot-a"
    with pytest.raises(Invalid, match="exact historical"):
        h.candidates.check_skills(
            "bot-a", [replace(exact, skill_version="2").to_dict()]
        )


@pytest.mark.asyncio
async def test_actual_dispatch_uses_new_name_only_handoff(production):
    h = production
    profile = await h.facade.create_product_profile(
        "named-dispatch", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(
        profile.id, "goal", candidate_scope_binding=TEST_BINDING
    )
    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    assert dispatch["status"] == "RUNNING"
    assert len(h.providers.sent) == 1
    assert all(
        set(binding) == {"operation", "skill_name", "protocol_ref"}
        for binding in dispatch["payload"]["operations"]
    )
    for binding in dispatch["payload"]["operations"]:
        assert f"{binding['skill_name']} skill" in dispatch["instruction"]
