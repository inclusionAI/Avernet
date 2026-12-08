"""Deferred Direct Skill removal uses the Bot fence, batched SQL and audit."""

from unittest.mock import Mock

import pytest
from sqlalchemy import event

from agentclaw.community.core.devices.services.device_context import (
    RuntimeBindingChangedError,
    RuntimeBindingTarget,
    expect_runtime_binding,
)
from agentclaw.community.core.models.skill import SkillSet, SkillSetSkill
from agentclaw.community.core.models.skill_installation_source import SkillInstallationSourceKind
from agentclaw.community.core.repository.implementations.bot.collab_log import BotCollabLogRepository
from agentclaw.community.core.repository.implementations.skill_center.tables import skill_installations
from agentclaw.community.core.skill_center.capability_projection_intent import (
    CapabilityProjectionIntent,
    defer_capability_projection,
)
from agentclaw.community.core.skill_center.errors import ApplyDesiredStateCommittedError
from ._capabilities_world import CapabilityWorld


WHO = dict(bot_id="bot-1", owner_id="entity-1", actor_id="owner", apply_id="apply")


def _installed(world):
    with world.db.orm_session() as session:
        return skill_installations.installed_ids(
            session, bot_id="bot-1", owner_id="entity-1", env="dev",
        )


def _seed(world, count):
    ids = [
        int(world.shared(f"skill-{i}", f"repo/skill-{i}", dependencies=[{"code": f"mcp.{i}"}])["id"])
        for i in range(count)
    ]
    with world.db.transactional_orm_session() as session:
        for i, skill_id in enumerate(ids):
            skill_installations.install(
                session, bot_id="bot-1", owner_id="entity-1", env="dev", skill_id=skill_id,
                source_kind=SkillInstallationSourceKind.DIRECT if i % 2 else None,
            )
    return ids


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [2, 40])
async def test_deferred_batch_has_constant_installation_sql_and_one_collab_insert(count, caplog):
    world = CapabilityWorld(device=True)
    ids = _seed(world, count)
    world.repo._snapshot = Mock(side_effect=AssertionError("old state is unnecessary"))
    world.repo._set_supply = Mock(wraps=world.repo._set_supply)
    direct = world.activation._inner
    direct._audit_log_repo = BotCollabLogRepository(world.db)
    direct._bot_address_resolver.resolve = Mock(wraps=direct._bot_address_resolver.resolve)
    statements = []

    @event.listens_for(world.db.engine, "before_cursor_execute")
    def count_sql(_conn, _cursor, statement, _params, _ctx, _executemany):
        statements.append(statement.lower())

    intent = CapabilityProjectionIntent("bot-1", "entity-1")
    with defer_capability_projection(intent), caplog.at_level("INFO"):
        result = await world.activation.remove_apply_skills_batch(**WHO, skill_ids=frozenset(ids))

    installation_sql = [sql for sql in statements if "ac_bot_skill_installation" in sql]
    assert len(installation_sql) == 3  # one SELECT and two DELETEs, even for 40
    assert sum(sql.startswith("insert into ac_bot_collab_log") for sql in statements) == 1
    assert len(direct._audit_log_repo.list_by_bot("bot-1", "owner")) == count
    assert len([r for r in caplog.records if "source_transition apply_id=apply" in r.message]) == count
    assert all(item.changed and not item.refused for item in result.values())
    assert not _installed(world)
    direct._bot_address_resolver.resolve.assert_called_once()
    world.repo._set_supply.assert_called_once()
    assert not world.runtime.scopes
    assert intent.scope().skills
    assert intent.scope().released_mcp == {f"mcp.{i}" for i in range(count)}


@pytest.mark.asyncio
async def test_batch_refuses_set_supply_and_missing_asset_but_removes_eligible_skills():
    world = CapabilityWorld(device=True)
    removed, supplied = _seed(world, 2)
    with world.db.transactional_orm_session() as session:
        row = SkillSet(name="active", user_id="entity-1", bolt_id="bot-1",
                       engine_type="moltis", is_active=True, env="dev")
        session.add(row)
        session.flush()
        session.add(SkillSetSkill(skill_set_id=row.id, skill_id=supplied, env="dev"))
    world.activation._inner._audit_log_repo = BotCollabLogRepository(world.db)
    with defer_capability_projection(CapabilityProjectionIntent("bot-1", "entity-1")):
        result = await world.activation.remove_apply_skills_batch(
            **WHO, skill_ids=frozenset({removed, supplied, 999_999}),
        )
    assert result[removed].changed
    assert result[supplied].refused and result[999_999].refused
    assert _installed(world) == {supplied}


@pytest.mark.asyncio
async def test_batch_preserves_binding_fence_and_reports_audit_failure_after_commit():
    world = CapabilityWorld(device=True)
    ids = frozenset(_seed(world, 2))
    direct = world.activation._inner
    direct._audit_log_repo = Mock()
    direct._audit_log_repo.insert_batch.side_effect = RuntimeError("audit unavailable")
    intent = CapabilityProjectionIntent("bot-1", "entity-1")
    with defer_capability_projection(intent):
        with expect_runtime_binding(RuntimeBindingTarget("bot-1", "owner", "entity-1", 999, "stale")):
            with pytest.raises(RuntimeBindingChangedError):
                await world.activation.remove_apply_skills_batch(**WHO, skill_ids=ids)
        assert _installed(world) == ids
        assert not intent.scope().skills
        direct._audit_log_repo.insert_batch.assert_not_called()
        with pytest.raises(ApplyDesiredStateCommittedError):
            await world.activation.remove_apply_skills_batch(**WHO, skill_ids=ids)
    assert not _installed(world)
    assert intent.scope().skills


@pytest.mark.asyncio
async def test_manifest_uses_skill_only_snapshot_and_passes_only_cleanup_candidates():
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from agentclaw.community.core.apply_engine.desired_state import Declaration, DesiredCapabilities
    from agentclaw.community.core.ports.skill_package_upload_port import LocalSkillDeletionBatch
    from .test_unified_capabilities import apply

    world = CapabilityWorld(device=True)
    direct_ids = _seed(world, 2)
    old = world.skills.create(dict(
        name="old", git_path="local://skills-local/old", user_id="entity-1", bolt_id="bot-1",
    ))
    old_id = int(old["id"])
    world.activation._inner._audit_log_repo = BotCollabLogRepository(world.db)
    world.activation.remove_apply_skill = AsyncMock(side_effect=AssertionError("single revoke"))
    world.materialiser._snapshot = Mock(wraps=world.materialiser._snapshot)
    world.repo.read_direct_skill_snapshot = Mock(wraps=world.repo.read_direct_skill_snapshot)
    world.uploads.delete_local_skills_batch = AsyncMock(
        return_value=LocalSkillDeletionBatch({old_id: "old"}, frozenset()),
    )
    intent = CapabilityProjectionIntent("bot-1", "entity-1")
    ctx = replace(world.ctx, capability_write_scope=lambda: defer_capability_projection(intent))

    result = await apply(ctx, world.materialiser, DesiredCapabilities(skills=Declaration(())))

    assert result.status.value == "SUCCEEDED", result
    assert result.categories[0].removals == ("skills/old", "skills/skill-0", "skills/skill-1")
    assert not (_installed(world) & set(direct_ids))
    world.materialiser._snapshot.assert_called_once_with(ctx)  # only the initial resolve
    world.repo.read_direct_skill_snapshot.assert_called_once()
    world.activation.remove_apply_skill.assert_not_awaited()
    world.uploads.delete_local_skills_batch.assert_awaited_once_with(
        bot_id="bot-1", owner_id="entity-1", actor_id="owner", skill_ids=frozenset({old_id}),
    )
