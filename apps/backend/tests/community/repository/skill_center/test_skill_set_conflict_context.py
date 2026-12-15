"""R3 diagnostics preserve resource identity without changing rule precedence."""

from dataclasses import FrozenInstanceError

import pytest

from agentclaw.community.adapters.http.openapi_v1.errors_payloads import error_data
from agentclaw.community.core.models.skill import Skill, SkillSet, SkillSetSkill
from agentclaw.community.core.models.mcp import SkillSetMCPServer
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import CapabilityDesiredStateRepository
from agentclaw.community.core.repository.implementations.skill_center.apply_cli_commands import validate_cli_targets
from agentclaw.community.core.skill_center.errors import CliSkillSetOwner, ConflictingSkillSet, SkillSetConflictContext, SkillSetControlPlaneConflictError
from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion, DefaultSkillsetSkillExclusion
from agentclaw.community.core.skill_center.skill_set_apply import BotCapabilityScope, DefaultExclusionChange, ResolvedSkillSetWrite, SkillSetSnapshot
from .capability_desired_state_support import _Database


SCOPE = BotCapabilityScope("bot", "owner", "openclaw", ("openclaw",), "teamclaw", "dev")
ARGS = dict(bot_id="bot", owner_id="owner", engine_type="openclaw", default_engine_types=("openclaw",))


def seed(*, ordinary=True, excluded=True):
    db = _Database()
    with db.transactional_orm_session() as session:
        session.add_all([
            Skill(id=1, name="weather-skill", git_path="git://weather-skill", env="dev"),
            SkillSet(id=10, name="default", is_default=True, user_id="", bolt_id="", engine_type="openclaw", env="dev"),
            SkillSet(id=20, name="ordinary", is_active=True, user_id="owner", bolt_id="bot", engine_type="openclaw", env="dev"),
            SkillSet(id=30, name="target", user_id="owner", bolt_id="bot", engine_type="openclaw", env="dev"),
            SkillSetSkill(skill_set_id=10, skill_id=1, env="dev"),
            SkillSetMCPServer(skill_set_id=10, server_code="weather", name="Weather", env="dev"),
        ])
        if ordinary:
            session.add_all([
                SkillSetSkill(skill_set_id=20, skill_id=1, env="dev"),
                SkillSetMCPServer(skill_set_id=20, server_code="weather", name="Weather", env="dev"),
            ])
        if excluded:
            session.add_all([
                DefaultSkillsetSkillExclusion(user_id="owner", bot_id="bot", skill_set_id=10, skill_id=1),
                DefaultSkillsetMcpExclusion(user_id="owner", bot_id="bot", skill_set_id=10, server_code="weather"),
            ])
    return db, CapabilityDesiredStateRepository(db)


@pytest.mark.parametrize("path", [
    "skill-add", "mcp-add", "skill-restore", "mcp-restore", "default-sync", "full-flush",
    "apply-skill", "apply-mcp", "apply-skill-restore", "apply-mcp-restore",
    "duplicate-skill", "duplicate-mcp", "apply-default-conflict",
])
def test_real_r3_paths_include_serializable_context(path):
    duplicate = path.startswith("duplicate-")
    _, repo = seed(ordinary=not duplicate, excluded=path not in {"default-sync", "full-flush", "apply-default-conflict"})
    with pytest.raises(SkillSetControlPlaneConflictError, match="RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET") as caught:
        if path == "skill-add":
            repo.add_skill(set_id="30", skill_id="1", **ARGS)
        elif path == "mcp-add":
            repo.add_mcp(set_id="30", server_code="weather", name="Weather", description=None, icon=None, platform_default_codes=frozenset(), **ARGS)
        elif path == "skill-restore":
            repo.unexclude_default_skill(set_id="10", skill_id="1", **ARGS)
        elif path == "mcp-restore":
            repo.unexclude_default_mcp(set_id="10", server_code="weather", platform_default_codes=frozenset(), **ARGS)
        elif path in {"default-sync", "full-flush"}:
            operation = repo.sync_default_installations if path == "default-sync" else repo.flush_installations
            operation(env="dev", **ARGS)
        else:
            kind = "mcp" if "mcp" in path else "skill"
            members = {"skill_ids": (1,)} if kind == "skill" else {"mcp_codes": ("weather",)}
            sets = (ResolvedSkillSetWrite("alpha", **members),)
            change = DefaultExclusionChange()
            if duplicate:
                sets += (ResolvedSkillSetWrite("beta", **members),)
            if path.endswith("restore"):
                sets = ()
                change = (DefaultExclusionChange(remove_skills=frozenset({(10, 1)})) if kind == "skill" else DefaultExclusionChange(remove_mcps=frozenset({(10, "weather")})))
            if path == "apply-default-conflict":
                sets = ()
            repo.replace_apply_skill_sets(
                scope=SCOPE, sets=sets, remove_names=(), default_change=change,
                platform_default_codes=frozenset(), mcp_catalog_entries={"weather": {"name": "Weather"}},
            )
    exc = caught.value
    assert str(exc) == exc.detail == "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET"
    context = exc.conflict_context
    assert context is not None
    assert context.bot_id == "bot"
    assert context.resource_type == ("mcp" if "mcp" in path else "skill")
    assert context.resource_id == ("weather" if "mcp" in path else "1")
    assert context.conflicting_skill_sets
    payload = error_data(exc)
    assert payload == {"conflict_context": context.to_dict()}
    assert isinstance(payload["conflict_context"]["conflicting_skill_sets"], list)
    if duplicate:
        assert [item.name for item in context.conflicting_skill_sets] == ["alpha", "beta"]
        assert all(item.id is None for item in context.conflicting_skill_sets)
    else:
        assert ConflictingSkillSet(20, "ordinary") in context.conflicting_skill_sets


@pytest.mark.parametrize("path", ["claimed", "duplicate", "restore", "direct-target"])
def test_apply_cli_r3_paths_keep_context(path):
    _, repo = seed()
    facts = (SkillSetSnapshot(20, "ordinary", None, False, True, (), (), cli_codes=("cli",)),)
    sets = (ResolvedSkillSetWrite("alpha", cli_codes=("cli",)),)
    with pytest.raises(SkillSetControlPlaneConflictError, match="RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET") as caught:
        if path == "direct-target":
            repo._require_apply_direct_cli_claims(frozenset({"cli"}), frozenset(), sets, "bot", facts)
        else:
            if path == "duplicate":
                sets += (ResolvedSkillSetWrite("beta", cli_codes=("cli",)),)
            validate_cli_targets(
                sets if path != "restore" else (), facts,
                frozenset({(20, "cli")}) if path != "duplicate" else frozenset(),
                frozenset(), frozenset(), frozenset(), frozenset({"cli"}) if path == "restore" else frozenset(),
                bot_id="bot",
            )
    assert caught.value.conflict_context.resource_type == "cli"
    assert caught.value.conflict_context.resource_code == "cli"
    assert caught.value.conflict_context.bot_id == "bot"
    assert caught.value.conflict_context.conflicting_skill_sets


def test_context_is_immutable_and_error_data_preserves_cli_owner_fields():
    context = SkillSetConflictContext("bot", "cli", "cli", "cli", "CLI", (ConflictingSkillSet(20, "ordinary"),))
    with pytest.raises(FrozenInstanceError):
        context.bot_id = "other"
    owner = CliSkillSetOwner(20, "ordinary", True)
    error = SkillSetControlPlaneConflictError("RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET", cli_owner=owner, conflict_context=context)
    assert error_data(error) == {
        "owning_skill_set_id": "20", "skill_set_name": "ordinary", "skill_set_is_active": True,
        "conflict_context": context.to_dict(),
    }
    assert error_data(SkillSetControlPlaneConflictError(cli_owner=owner)) == {
        "owning_skill_set_id": "20", "skill_set_name": "ordinary", "skill_set_is_active": True,
    }
