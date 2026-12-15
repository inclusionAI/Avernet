"""Exercise DEFAULT_ONLY membership and SQL counts on SQLite."""

import re

import pytest
from sqlalchemy import event

from agentclaw.community.core.models.mcp import BotMCPInstallation, SkillSetMCPServer
from agentclaw.community.core.models.skill import BotSkillInstallation, Skill, SkillSet, SkillSetSkill
from agentclaw.community.core.models.skill_installation_source import (
    BotSkillInstallationSource,
    SkillInstallationSourceKind,
)
from agentclaw.community.core.repository.capability_desired_state_types import InstallationFlushPlan
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.tables import skill_installations
from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError
from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion, DefaultSkillsetSkillExclusion

from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

from .capability_desired_state_support import _Database


SYNC_SCOPE = dict(bot_id="bot", owner_id="owner", env="dev", engine_type="openclaw")


def _seed(db: _Database, set_count: int) -> None:
    with db.sessions.begin() as session:
        session.add_all([
            SkillSet(id=1, name="default", bolt_id="", user_id="", is_default=True,
                     env="dev", engine_type="openclaw"),
            Skill(id=1, name="default", git_path="git://default", env="dev"),
            Skill(id=2, name="excluded", git_path="git://excluded", env="dev"),
            Skill(id=3, name="withdrawn", git_path="git://withdrawn", env="dev"),
            SkillSetSkill(skill_set_id=1, skill_id=1, env="dev"),
            SkillSetSkill(skill_set_id=1, skill_id=2, env="dev"),
            DefaultSkillsetSkillExclusion(
                bot_id="bot", user_id="owner", skill_set_id=1, skill_id=2,
            ),
            DefaultSkillsetMcpExclusion(
                bot_id="bot", user_id="owner", skill_set_id=1, server_code="active",
            ),
            DefaultSkillsetMcpExclusion(
                bot_id="bot", user_id="owner", skill_set_id=1, server_code="inactive",
            ),
        ])
        for code in ("default", "active", "inactive"):
            session.add(SkillSetMCPServer(skill_set_id=1, server_code=code, name=code, env="dev"))
        if not set_count:
            return
        for index in range(set_count):
            set_id = 100 + index
            repo_id = 1000 + 2 * index
            center_uuid = f"center-{index}"
            active = index % 2 == 0
            session.add_all([
                SkillSet(id=set_id, name=f"ordinary-{index}", bolt_id="bot", user_id="owner",
                         is_active=active, env="dev", engine_type="openclaw"),
                Skill(id=repo_id, name=f"repo-{index}", git_path=f"git://repo-{index}", env="dev"),
                Skill(id=repo_id + 1, name=center_uuid, git_path=f"center://{center_uuid}",
                      skill_uuid=center_uuid, version=2, status="PUBLISHED", env="dev"),
                SkillSetSkill(skill_set_id=set_id, skill_id=repo_id, env="dev"),
                SkillSetSkill(skill_set_id=set_id, skill_id=10000 + index,
                              skill_uuid=center_uuid, env="dev"),
                SkillSetMCPServer(skill_set_id=set_id, server_code=f"mcp-{index}",
                                  name=f"mcp-{index}", env="dev"),
            ])
        session.add_all([
            SkillSetSkill(skill_set_id=100, skill_id=2, env="dev"),
            SkillSetMCPServer(skill_set_id=100, server_code="active", name="active", env="dev"),
        ])
        session.add(SkillSetSkill(skill_set_id=100, skill_id=3, env="prod"))
        if set_count > 1:
            session.add(SkillSetMCPServer(
                skill_set_id=101, server_code="inactive", name="inactive", env="dev",
            ))

    for asset_id, env, tenant in ((50, "prod", "teamclaw"), (51, "dev", "other-tenant")):
        with avernet_tenant_scope(tenant), db.sessions.begin() as session:
            session.add_all([
                Skill(id=asset_id, name="foreign-center", git_path="center://center-0",
                      skill_uuid="center-0", version=99, status="PUBLISHED",
                      env=env, avernet_tenant=tenant),
                SkillSetMCPServer(skill_set_id=100, server_code="inactive", name="inactive",
                                  env=env, avernet_tenant=tenant),
            ])


def _reset_installations(db: _Database, set_count: int, *, drift: bool) -> None:
    with db.sessions.begin() as session:
        session.query(BotSkillInstallationSource).delete()
        session.query(BotSkillInstallation).delete()
        session.query(BotMCPInstallation).delete()
        # Former Default installations are kept when an ordinary Set is active.
        skill_ids = {1000 + 2 * index for index in range(0, set_count, 2)}
        if drift:
            skill_ids |= {3} | {1000 + 2 * index for index in range(1, set_count, 2)}
        else:
            skill_ids.add(1)
            session.add(BotMCPInstallation(bot_id="bot", owner_id="owner", server_code="default", env="dev"))
        for skill_id in sorted(skill_ids):
            skill_installations.install(
                session, bot_id="bot", owner_id="owner", skill_id=skill_id, env="dev",
                source_kind=SkillInstallationSourceKind.DEFAULT, source_set_id=1,
            )


def _expected_plan(set_count: int, *, drift: bool) -> InstallationFlushPlan:
    retired = ({3} | {1000 + 2 * index for index in range(1, set_count, 2)}) if drift else set()
    return InstallationFlushPlan(
        member_skill_ids=frozenset({1, 2} | set(range(1000, 1000 + 2 * set_count))),
        skills_to_install=frozenset({1}),
        skills_to_uninstall=frozenset(retired),
        mcps_to_install=frozenset({"default"}),
        mcps_to_uninstall=frozenset({"inactive"}),
    )


@pytest.mark.parametrize("set_count", [1, 4, 16])
@pytest.mark.parametrize("drift", [False, True])
def test_default_only_plan_and_installations(set_count, drift):
    db = _Database()
    _seed(db, set_count)
    _reset_installations(db, set_count, drift=drift)

    repository = CapabilityDesiredStateRepository(db)
    assert repository.sync_default_installations(**SYNC_SCOPE) == _expected_plan(set_count, drift=drift)
    with db.orm_session() as session:
        assert {row.skill_id for row in session.query(BotSkillInstallation)} == (
            {1} | {1000 + 2 * index for index in range(0, set_count, 2)}
        )
        assert {row.server_code for row in session.query(BotMCPInstallation)} == {"default"}


@pytest.mark.parametrize("set_count", [0, 1, 4, 16, 1001])
def test_default_only_resolver_ordinary_membership_sql_scales_by_batch(set_count):
    db = _Database()
    _seed(db, set_count)

    repository = CapabilityDesiredStateRepository(db)
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        with db.orm_session() as session:
            repository._resolve_default_sync_plan(session, **SYNC_SCOPE, default_engine_types=None)
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)

    batches = (set_count + 499) // 500
    assert sum(bool(re.search(r"\bFROM ac_skill_set\b", sql)) for sql in statements) == 3
    assert sum("ac_skill_set_skill.skill_set_id IN" in sql for sql in statements) == batches * 3
    active_batches = ((set_count + 1) // 2 + 499) // 500
    assert sum("ac_skill_set_mcp.skill_set_id IN" in sql for sql in statements) == active_batches


@pytest.mark.parametrize("missing_uuid", [None, "  "])
@pytest.mark.parametrize("active", [False, True])
def test_default_only_rejects_malformed_center_membership_in_either_set(missing_uuid, active):
    db = _Database()
    _seed(db, 4)
    with db.sessions.begin() as session:
        set_id = 100 if active else 101
        center_id = 1001 if active else 1003
        session.add(SkillSetSkill(skill_set_id=set_id, skill_id=center_id, skill_uuid=missing_uuid, env="dev"))

    repository = CapabilityDesiredStateRepository(db)
    with pytest.raises(SkillSetControlPlaneConflictError, match="CENTER_MEMBERSHIP_IDENTITY_MISSING"):
        repository.sync_default_installations(**SYNC_SCOPE)
    with db.orm_session() as session:
        assert session.query(BotSkillInstallation).count() == 0
        assert session.query(BotMCPInstallation).count() == 0
