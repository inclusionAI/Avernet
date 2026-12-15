"""Real reader/storage regressions for MCP consumers without reconciliation."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import event

from agentclaw.community.core.models.mcp import BotMCPInstallation, SkillSetMCPServer
from agentclaw.community.core.models.skill import BotSkillInstallation, Skill, SkillSet, SkillSetSkill
from agentclaw.community.core.mcp.scoped_config_flow import HeaderGroup, write_scoped_config
from agentclaw.community.core.mcp.config_flow import write_unified_config
from agentclaw.community.core.repository.implementations.bot.scoped_mcp_config import ScopedMCPConfigRepository, _supplies_mcp
from agentclaw.community.core.repository.implementations.skill_center.mcp_default_exclusion import MCPDefaultExclusionReader
from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion
from agentclaw.community.core.skill_center.runtime_projection_contract import RuntimeProjectionResult
from agentclaw.community.core.skill_center.services.effective_mcp_state_reader import EffectiveMCPStateReader
from agentclaw.community.plugin_api.models import BotModel
from tests.community.core.apply_engine._mcp_config_support import McpWorld


@pytest.fixture
def world():
    world = McpWorld()
    env = world.bot["env"]
    with world.db.transactional_orm_session() as session:
        session.add(BotModel(
            bot_id="bad-bot", owner_id="owner", entity_id="entity-1", entity_type="staff",
            creator_id="owner", active_engine="moltis", env=env,
        ))
        session.add_all([
            SkillSet(id=10, name="default", is_default=True, engine_type="moltis", user_id="", bolt_id="", env=env),
            SkillSet(id=20, name="conflicting", is_active=True, engine_type="moltis", user_id="entity-1", bolt_id="bad-bot", env=env),
            SkillSetMCPServer(skill_set_id=10, server_code="weather", name="Weather", env=env),
            Skill(id=101, name="default-skill", git_path="git://default-skill", mcp_dependencies='["not-materialized-dependency"]', env=env),
            SkillSetSkill(skill_set_id=10, skill_id=101, env=env),
            SkillSetSkill(skill_set_id=20, skill_id=101, env=env),
        ])
    world.effective = EffectiveMCPStateReader(
        world.capabilities, MCPDefaultExclusionReader(world.db), world.bots, world.policy,
    )
    world.config._capability_reader = world.effective
    return world


def test_real_effective_reader_never_flushes_and_combines_installed_sources(world):
    env = world.bot["env"]
    with world.db.transactional_orm_session() as session:
        session.add_all([
            BotMCPInstallation(bot_id="bot-1", owner_id="entity-1", server_code="direct", env=env),
            BotMCPInstallation(bot_id="bot-1", owner_id="entity-1", server_code="ordinary", env=env),
            Skill(id=102, name="installed-skill", git_path="git://installed", mcp_dependencies='["dependency"]', env=env),
            BotSkillInstallation(bot_id="bot-1", owner_id="entity-1", skill_id=102, env=env),
        ])
    world.policy = MagicMock()
    world.policy.server_codes_for.return_value = {"platform", "platform-excluded"}
    world.effective._platform_default_mcp_policy = world.policy
    with world.db.transactional_orm_session() as session:
        session.add(DefaultSkillsetMcpExclusion(user_id="entity-1", bot_id="bot-1", skill_set_id=10, server_code="platform-excluded"))
    statements = []
    def record(_conn, _cursor, statement, *_):
        statements.append(statement)
    event.listen(world.db.engine, "before_cursor_execute", record)
    try:
        codes = world.effective.effective_mcp_server_codes(bot_id="bot-1", owner_id="owner")
        # A different Bot's Default Skill conflict cannot poison MCP consumption.
        assert world.effective.effective_mcp_server_codes(bot_id="bad-bot", owner_id="owner") == {"weather", "platform", "platform-excluded"}
    finally:
        event.remove(world.db.engine, "before_cursor_execute", record)
    assert codes == {"weather", "direct", "ordinary", "dependency", "platform"}
    assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for sql in statements)
    with world.db.orm_session() as session:
        assert session.query(BotMCPInstallation).filter_by(server_code="weather").count() == 0
    with world.db.transactional_orm_session() as session:
        session.add(DefaultSkillsetMcpExclusion(user_id="entity-1", bot_id="bot-1", skill_set_id=10, server_code="weather"))
    assert "weather" not in world.effective.effective_mcp_server_codes(bot_id="bot-1", owner_id="owner")


def test_real_supply_reads_global_defaults_without_locks(world):
    statements = []
    def record(state):
        statement = state.statement
        if any(name in str(statement) for name in ("ac_skill_set", "ac_skillset")):
            statements.append(statement)
    from sqlalchemy.orm import Session
    event.listen(Session, "do_orm_execute", record)
    try:
        with world.db.orm_session() as session:
            bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
            assert _supplies_mcp(session, bot, "weather")
    finally:
        event.remove(Session, "do_orm_execute", record)
    assert statements
    assert all(getattr(statement, "_for_update_arg", None) is None for statement in statements)
    with world.db.transactional_orm_session() as session:
        session.add(DefaultSkillsetMcpExclusion(user_id="entity-1", bot_id="bot-1", skill_set_id=10, server_code="weather"))
    with world.db.orm_session() as session:
        bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
        assert not _supplies_mcp(session, bot, "weather")


def test_scoped_config_commits_both_bots_and_retains_one_projection_conflict(world):
    projection = MagicMock(defer_enabled=False)
    async def project(**kw):
        # Exercise real reconciliation only during runtime projection.
        world.capabilities.synchronize_installations(bot_id=kw["bot_id"], owner_id="owner")
        return RuntimeProjectionResult.converged()
    projection.project_competing_change = AsyncMock(side_effect=project)
    result = asyncio.run(write_scoped_config(
        user_id="owner", server_code="weather", endpoint_env="PROD", transport_protocol="STREAMABLE_HTTP",
        params=(HeaderGroup("X-Region", "east", ()),),
        config_service=world.config, bot_config_repo=world.overrides, bot_repo=world.bots,
        command_repo=ScopedMCPConfigRepository(world.db), market_service=world.center,
        sync_service=MagicMock(), capability_reader=world.effective, capability_projection=projection,
    ))
    by_bot = {item["bot_id"]: item for item in result.sync_results}
    assert by_bot["bot-1"]["synced"] is True
    assert by_bot["bad-bot"]["synced"] is False
    assert by_bot["bad-bot"]["reason"] == "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET"
    assert by_bot["bad-bot"]["conflict_context"]["conflicting_skill_sets"] == [{"id": 20, "name": "conflicting"}]
    assert world.config.get_user_unified_config("owner", "weather")["headers"] == {"X-Region": "east"}


def test_unified_config_retains_per_bot_conflict_and_durable_user_config(world):
    # The batch boundary is tested with real Bot fan-out in the sync service suite.
    # Here the real validation reader must admit both consumers before persisting.
    sync = MagicMock()
    async def deliver(**kwargs):
        assert set(kwargs["target_bot_ids"]) == {"bot-1", "bad-bot"}
        results = []
        from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError
        for bot_id in kwargs["target_bot_ids"]:
            try:
                world.capabilities.synchronize_installations(bot_id=bot_id, owner_id="owner")
                results.append({"bot_id": bot_id, "synced": True})
            except SkillSetControlPlaneConflictError as exc:
                results.append({"bot_id": bot_id, "synced": False, "reason": exc.detail, "conflict_context": exc.conflict_context.to_dict()})
        return {"success": True, "sync_results": results}
    sync.sync_mcp_detail_to_all_bots = AsyncMock(side_effect=deliver)
    result = asyncio.run(write_unified_config(
        user_id="owner", server_code="weather", entity_id="entity-1", entity_type="staff",
        api_key=None,
        headers={"X-Region": "east"},
        endpoint_env="PROD",
        transport_protocol="STREAMABLE_HTTP",
        config_service=world.config, market_service=world.center, sync_service=sync,
    ))
    assert sum(item["synced"] for item in result.sync_results) == 1
    bad = next(item for item in result.sync_results if not item["synced"])
    assert bad["reason"] == "RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET"
    assert bad["conflict_context"]["resource_id"] == "101"
    assert world.config.get_user_unified_config("owner", "weather")["headers"] == {"X-Region": "east"}


@pytest.mark.parametrize("boundary", ["set-env", "set-tenant", "member-env", "member-tenant", "engine"])
def test_unmaterialized_default_supply_respects_scope(world, boundary):
    with world.db.transactional_orm_session() as session:
        row = session.query(SkillSet if boundary.startswith("set-") or boundary == "engine" else SkillSetMCPServer).filter_by(
            **({"id": 10} if boundary.startswith("set-") or boundary == "engine" else {"skill_set_id": 10})
        ).one()
        if boundary.endswith("env"):
            row.env = "other-env"
        elif boundary.endswith("tenant"):
            row.avernet_tenant = "other-tenant"
        else:
            row.engine_type = "other-engine"
    assert "weather" not in world.effective.effective_mcp_server_codes(bot_id="bot-1", owner_id="owner")
    with world.db.orm_session() as session:
        bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
        assert not _supplies_mcp(session, bot, "weather")


def test_readonly_input_port_does_not_invoke_either_reconciliation_mode(world):
    from unittest.mock import patch
    with patch.object(world.desired, "flush_installations", wraps=world.desired.flush_installations) as full:
        with patch.object(world.desired, "sync_default_installations", wraps=world.desired.sync_default_installations) as default:
            assert world.effective.effective_mcp_server_codes(bot_id="bad-bot", owner_id="owner") == {"weather"}
    full.assert_not_called()
    default.assert_not_called()


@pytest.mark.parametrize("layout_default_exists", [True, False])
def test_default_engine_precedence_matches_transactional_supply(world, layout_default_exists):
    env = world.bot["env"]
    with world.db.transactional_orm_session() as session:
        bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
        bot.active_engine = "claude_code"
        bot.template_type = "applicationCoding"
        session.query(SkillSet).filter_by(id=10).one().engine_type = "claude_code"
        if layout_default_exists:
            session.add_all([
                SkillSet(id=11, name="layout-default", is_default=True, user_id="", bolt_id="", engine_type="aicoding", env=env),
                SkillSetMCPServer(skill_set_id=11, server_code="layout-weather", name="Layout Weather", env=env),
            ])
    # Isolate platform policy; test the two real persisted Default read paths.
    policy = MagicMock()
    policy.server_codes_for.return_value = frozenset()
    world.effective._platform_default_mcp_policy = policy
    codes = world.effective.effective_mcp_server_codes(bot_id="bot-1", owner_id="owner")
    assert codes == ({"layout-weather"} if layout_default_exists else {"weather"})
    with world.db.orm_session() as session:
        bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
        assert _supplies_mcp(session, bot, "weather") is (not layout_default_exists)
        assert _supplies_mcp(session, bot, "layout-weather") is layout_default_exists


@pytest.mark.parametrize("is_active", [True, False])
@pytest.mark.parametrize("excluded", [True, False])
def test_owned_legacy_default_supply_without_materialization(world, is_active, excluded):
    env = world.bot["env"]
    with world.db.transactional_orm_session() as session:
        bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
        bot.active_engine = "claude_code"
        bot.template_type = "applicationCoding"
        session.add_all([
            SkillSet(id=30, name="legacy-default", is_default=True, is_active=is_active,
                     user_id="entity-1", bolt_id="bot-1", engine_type="claude_code", env=env),
            SkillSetMCPServer(skill_set_id=30, server_code="legacy-weather", name="Legacy Weather", env=env),
        ])
        if excluded:
            session.add(DefaultSkillsetMcpExclusion(
                user_id="entity-1", bot_id="bot-1", skill_set_id=30, server_code="legacy-weather",
            ))
    scope = dict(bot_id="bot-1", owner_id="entity-1", engine_type="claude_code",
                 default_engine_types=("aicoding", "claude_code"))
    assert world.desired.list_sets(**scope) == []
    assert [row["id"] for row in world.desired.list_sets(**scope, include_owned_defaults=True)] == ["30"]
    statements = []
    def record(_conn, _cursor, statement, *_):
        statements.append(statement)
    from unittest.mock import patch
    event.listen(world.db.engine, "before_cursor_execute", record)
    try:
        with patch.object(world.desired, "flush_installations") as full, patch.object(world.desired, "sync_default_installations") as default:
            codes = world.effective.effective_mcp_server_codes(bot_id="bot-1", owner_id="owner")
            assert ("legacy-weather" in codes) is (not excluded)
            with world.db.orm_session() as session:
                bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
                assert _supplies_mcp(session, bot, "legacy-weather") is (not excluded)
                assert session.query(BotMCPInstallation).filter_by(server_code="legacy-weather").count() == 0
        full.assert_not_called()
        default.assert_not_called()
    finally:
        event.remove(world.db.engine, "before_cursor_execute", record)
    assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for sql in statements)


@pytest.mark.parametrize("boundary", ["set-env", "set-tenant", "member-env", "member-tenant", "engine", "owner", "bot"])
def test_owned_legacy_default_supply_respects_scope(world, boundary):
    env = world.bot["env"]
    with world.db.transactional_orm_session() as session:
        skill_set = SkillSet(id=30, name="legacy-default", is_default=True, is_active=False,
                             user_id="entity-1", bolt_id="bot-1", engine_type="moltis", env=env)
        member = SkillSetMCPServer(skill_set_id=30, server_code="legacy-weather", name="Legacy Weather", env=env)
        session.add_all([skill_set, member])
    with world.db.transactional_orm_session() as session:
        skill_set = session.query(SkillSet).filter_by(id=30).one()
        member = session.query(SkillSetMCPServer).filter_by(skill_set_id=30).one()
        row = member if boundary.startswith("member-") else skill_set
        if boundary.endswith("env"):
            row.env = "other-env"
        elif boundary.endswith("tenant"):
            row.avernet_tenant = "other-tenant"
        elif boundary == "engine":
            row.engine_type = "other-engine"
        elif boundary == "owner":
            row.user_id = "other-entity"
        else:
            row.bolt_id = "other-bot"
    assert "legacy-weather" not in world.effective.effective_mcp_server_codes(bot_id="bot-1", owner_id="owner")
    with world.db.orm_session() as session:
        bot = session.query(BotModel).filter_by(bot_id="bot-1").one()
        assert not _supplies_mcp(session, bot, "legacy-weather")
