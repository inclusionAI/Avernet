"""Exercise Default Skill rollout through real config and Installation repositories."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Barrier
from unittest.mock import Mock

import pytest
from sqlalchemy import event

from agentclaw.community.core.apply_engine.materialisers.capabilities_types import (
    default_delta,
)
from agentclaw.community.core.base import Base
from agentclaw.community.core.common_config.models import DEFAULT_SKILL_ALLOWLIST_KEY
from agentclaw.community.core.common_config.service import CommonConfigService
from agentclaw.community.core.models.skill import Skill, SkillSet, SkillSetSkill
from agentclaw.community.core.models.space_skill import SkillVersion
from agentclaw.community.core.models.skill_installation_source import (
    SkillInstallationSourceKind,
)
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.config.common_config import (
    CommonConfigRepository,
)
from agentclaw.community.core.repository.implementations.skill_center import (
    apply_claim_commands,
    direct_installation_commands,
)
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.default_skill_allowlist_ops import (
    DefaultSkillAllowlistOpsRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.skill import (
    SkillSetRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.tables import (
    default_exclusions,
    skill_installations,
)
from agentclaw.community.core.skill_center.default_skill_allowlist import (
    DefaultSkillAllowlistConfig,
    DefaultSkillAllowlistConfigError,
)
from agentclaw.community.core.skill_center.default_skill_allowlist_ops_protocol import (
    AllowlistEdit,
    DefaultSkillAllowlistOpsError,
)
from agentclaw.community.core.skill_center.errors import (
    SkillSetControlPlaneConflictError,
)
from agentclaw.community.core.skill_center.installation_read_config import (
    InstallationReadConfig,
)
from agentclaw.community.core.skill_center.services.bot_capability_state_reader import (
    BotCapabilityStateReader,
)
from agentclaw.community.core.skill_center.services.default_skill_allowlist_ops_service import (
    DefaultSkillAllowlistOpsService,
)
from agentclaw.community.core.skill_center.services.skill_auth_service import (
    SkillAuthService,
)
from agentclaw.community.core.skill_center.services.installation_backfill_service import (
    InstallationBackfillService,
)
from agentclaw.community.core.skill_center.services.skill_set_service import (
    SkillSetService,
)
from agentclaw.community.core.skill_center.skill_set_apply import BotCapabilityScope
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.plugins.community.sqlite_database import CommunitySqliteDatabase
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from tests.community.repository.skill_center.capability_desired_state_support import (
    _Database,
)


BOT = {
    "bot_id": "bot",
    "entity_id": "team_456",
    "owner_id": "1234",
    "env": "dev",
    "active_engine": "openclaw",
}
ADDRESS = {
    "bot_id": BOT["bot_id"],
    "owner_id": BOT["entity_id"],
    "engine_type": "openclaw",
}


@pytest.fixture
def rollout():
    db = _Database()
    with db.orm_session() as session:
        session.add(BotModel(**BOT, creator_id="1234", entity_type="team"))
        session.add_all(
            [
                Skill(name="gray", git_path="git://gray", env="dev"),
                Skill(name="other", git_path="git://other", env="dev"),
                Skill(name="legacy", git_path="center://old", env="dev"),
                SkillSet(
                    name="default",
                    is_default=True,
                    bolt_id="",
                    user_id="",
                    engine_type="openclaw",
                    env="dev",
                ),
            ]
        )
        session.flush()
    configs = CommonConfigRepository(db)
    config_reader = Mock(wraps=configs)
    ops = DefaultSkillAllowlistOpsService(
        configs, DefaultSkillAllowlistOpsRepository(db)
    )
    repo = CapabilityDesiredStateRepository(
        db, DefaultSkillAllowlistConfig(config_reader)
    )
    return db, configs, config_reader, ops, repo


def _members(db):
    with db.orm_session() as session:
        session.add_all(
            [
                SkillSetSkill(skill_set_id=1, skill_id=skill_id, env="dev")
                for skill_id in (1, 2)
            ]
        )


def _put(ops, staff_ids=(), *, revision=0, force=False, skill_id=1):
    return ops.edit(
        AllowlistEdit(
            "put", skill_id, revision, staff_ids, force_existing_default=force
        ),
        actor_id="89",
    )


def _patch(ops, revision, *, add=(), remove=()):
    return ops.edit(AllowlistEdit("patch", 1, revision, add, remove), actor_id="89")


def _sources(db):
    with db.orm_session() as session:
        return skill_installations.sources(
            session, bot_id=BOT["bot_id"], owner_id=BOT["entity_id"], env="dev"
        )


def _install(db, source):
    with db.orm_session() as session:
        skill_installations.install(
            session,
            bot_id=BOT["bot_id"],
            owner_id=BOT["entity_id"],
            env="dev",
            skill_id=1,
            source_kind=source,
            source_set_id=1 if source == SkillInstallationSourceKind.DEFAULT else None,
        )


@pytest.mark.parametrize("sync_only", [False, True])
def test_creation_and_sync_follow_real_bot_owner_and_read_once(rollout, sync_only):
    db, _, reads, ops, repo = rollout
    assert _put(ops, (" team_456 ",))["revision"] == 1
    _members(db)
    reader = BotCapabilityStateReader(
        repo, Mock(), Mock(), Mock(), InstallationReadConfig(sync_only)
    )

    reader.initialize_installations(bot_id="bot", owner_id="team_456", bot=BOT)
    assert reads.get_by_biz_param.call_count == 1
    assert _sources(db) == {2: ("DEFAULT", 1)}
    assert [skill["id"] for skill in repo.list_skills(**ADDRESS, set_id="1")] == ["2"]
    assert repo.list_member_skill_ids(**ADDRESS) == {2}

    _patch(ops, 1, add=(" 1234 ",))
    reads.reset_mock()
    assert reader.synchronize_installations(
        bot_id="bot", owner_id="team_456", bot=BOT
    ).member_skill_ids == {1, 2}
    assert reads.get_by_biz_param.call_count == 1
    assert _sources(db) == {1: ("DEFAULT", 1), 2: ("DEFAULT", 1)}

    _patch(ops, 2, remove=("001234",))
    reads.reset_mock()
    assert reader.synchronize_installations(
        bot_id="bot", owner_id="team_456", bot=BOT
    ).member_skill_ids == {2}
    assert reads.get_by_biz_param.call_count == 1
    assert _sources(db) == {2: ("DEFAULT", 1)}
    with db.orm_session() as session:
        assert (
            default_exclusions.all_skill_exclusions(
                session, bot_id="bot", owner_id="team_456"
            )
            == set()
        )

    ops.edit(AllowlistEdit("delete", 1, 3), actor_id="89")
    reader.synchronize_installations(bot_id="bot", owner_id="team_456", bot=BOT)
    assert _sources(db) == {1: ("DEFAULT", 1), 2: ("DEFAULT", 1)}


@pytest.mark.parametrize("source", [SkillInstallationSourceKind.DIRECT, None])
def test_backfill_preserves_direct_and_unknown(rollout, source):
    db, _, reads, ops, repo = rollout
    _put(ops, ("1234",))
    _members(db)
    _install(db, source)
    _patch(ops, 1, remove=("1234",))
    bots = Mock()
    bots.get_by_id_and_owner.return_value = BOT
    InstallationBackfillService(repo, bots).backfill_bot(bot_id="bot", owner_id="1234")
    assert reads.get_by_biz_param.call_count == 1
    with db.orm_session() as session:
        assert skill_installations.installed_ids(
            session, bot_id="bot", owner_id="team_456", env="dev"
        ) == {1, 2}
    assert _sources(db).get(1) == (("DIRECT", None) if source else None)


def test_unexclude_and_stale_apply_cannot_bypass_policy(rollout):
    db, _, _, ops, repo = rollout
    _put(ops, ("1234",))
    _members(db)
    with db.orm_session() as session:
        default_exclusions.exclude_skill(
            session, bot_id="bot", owner_id="team_456", set_id=1, skill_id=1
        )
    scope = BotCapabilityScope(
        "bot", "team_456", "openclaw", ("openclaw",), "teamclaw", "dev", staff_id="1234"
    )
    previous = repo.read_apply_snapshot(scope=scope, platform_default_codes=frozenset())

    _patch(ops, 1, remove=("1234",))
    with pytest.raises(
        SkillSetControlPlaneConflictError, match="DEFAULT_SKILL_OWNER_NOT_ALLOWED"
    ):
        repo.unexclude_default_skill(**ADDRESS, set_id="1", skill_id="1")
    with pytest.raises(
        SkillSetControlPlaneConflictError, match="DEFAULT_SKILL_OWNER_NOT_ALLOWED"
    ):
        repo.replace_apply_skill_sets(
            scope=scope,
            sets=(),
            remove_names=(),
            default_change=default_delta(previous, True),
            platform_default_codes=frozenset(),
            mcp_catalog_entries={},
        )
    snapshot = repo.read_apply_snapshot(scope=scope, platform_default_codes=frozenset())
    assert default_delta(snapshot, False).add_skills == {(1, 2)}
    assert not default_delta(snapshot, True).remove_skills
    repo.replace_apply_skill_sets(
        scope=scope,
        sets=(),
        remove_names=(),
        default_change=default_delta(snapshot, False),
        platform_default_codes=frozenset(),
        mcp_catalog_entries={},
    )
    with db.orm_session() as session:
        assert default_exclusions.all_skill_exclusions(
            session, bot_id="bot", owner_id="team_456"
        ) == {(1, 1), (1, 2)}


@pytest.mark.parametrize("install", ["install_skill", "claim_apply_skill", "ordinary"])
def test_hidden_default_does_not_block_other_sources(rollout, install):
    db, _, _, ops, repo = rollout
    _put(ops)
    _members(db)
    if install == "ordinary":
        ordinary = repo.create_set(**ADDRESS, name="ordinary", description=None)
        repo.add_skill(**ADDRESS, set_id=str(ordinary["id"]), skill_id="1")
        repo.set_skill_set_active(**ADDRESS, set_id=str(ordinary["id"]), active=True)
        assert _sources(db)[1][0] == "SKILL_SET"
    else:
        getattr(repo, install)(**ADDRESS, skill_id="1", default_engine_types=("openclaw",))
        assert _sources(db)[1] == ("DIRECT", None)


@pytest.mark.parametrize(
    ("module", "command", "conflict"),
    [
        (direct_installation_commands, "install_skill", "RESOURCE_MANAGED_BY_SKILL_SET"),
        (direct_installation_commands, "uninstall_skill", "RESOURCE_MANAGED_BY_SKILL_SET"),
        (apply_claim_commands, "claim_apply_skill", "APPLY_SET_SUPPLIED"),
        (apply_claim_commands, "remove_apply_skill", "APPLY_SET_SUPPLIED"),
    ],
)
def test_standalone_direct_skill_write_rechecks_policy(
    rollout, monkeypatch, module, command, conflict
):
    db, _, _, ops, repo = rollout
    _put(ops, ("1234",))
    _members(db)
    _install(db, SkillInstallationSourceKind.DEFAULT)
    _patch(ops, 1, remove=("1234",))
    assert not repo.default_skill_eligibility(bot_id="bot", owner_id="team_456").is_allowed(1)

    lock_bot = module.lock_bot_capabilities

    def grant_before_lock(session, **address):
        # Commit the operator change just before the command takes its Bot fence.
        _patch(ops, 2, add=("1234",))
        lock_bot(session, **address)

    monkeypatch.setattr(module, "lock_bot_capabilities", grant_before_lock)

    with pytest.raises(SkillSetControlPlaneConflictError, match=conflict):
        getattr(repo, command)(**ADDRESS, skill_id="1", default_engine_types=("openclaw",))

    assert _sources(db) == {1: ("DEFAULT", 1)}


@pytest.mark.parametrize("eligible", [False, True])
def test_deferred_direct_skill_cleanup_uses_owner_allowlist(rollout, eligible):
    db, _, _, ops, repo = rollout
    _put(ops, ("1234",) if eligible else ())
    _members(db)
    _install(db, SkillInstallationSourceKind.DIRECT)
    scope = BotCapabilityScope(
        "bot", "team_456", "openclaw", ("openclaw",), "teamclaw", "dev", staff_id="1234"
    )

    snapshot = repo.read_direct_skill_snapshot(scope=scope)
    assert snapshot.sets[0].skill_ids == ((1, 2) if eligible else (2,))
    assert snapshot.hidden_default_skills == (frozenset() if eligible else {(1, 1)})

    result = repo.remove_apply_skills_batch(
        **ADDRESS, skills={1: "gray"}, default_engine_types=("openclaw",)
    )

    assert result[1].refused is eligible
    assert result[1].changed is not eligible
    assert _sources(db) == ({1: ("DIRECT", None)} if eligible else {})


def test_unknown_guard_cannot_be_forced_and_does_not_publish_revision(rollout):
    db, _, _, ops, _ = rollout
    _install(db, None)
    with pytest.raises(
        DefaultSkillAllowlistOpsError, match="UNKNOWN_INSTALLATIONS"
    ) as error:
        _put(ops, force=True)
    assert error.value.affected_bots == 1
    assert ops.list_rules() == {"revision": 0, "enabled": False, "rules": []}


def test_existing_default_guard_uses_staff_and_explicit_force(rollout):
    db, _, _, ops, _ = rollout
    _install(db, SkillInstallationSourceKind.DEFAULT)
    with pytest.raises(
        DefaultSkillAllowlistOpsError, match="EXISTING_DEFAULT_INSTALLATIONS"
    ) as error:
        _put(ops, ("team_456",))
    assert error.value.affected_bots == 1
    assert _put(ops, force=True)["revision"] == 1
    with pytest.raises(DefaultSkillAllowlistOpsError, match="REVISION_CONFLICT"):
        _patch(ops, 0, add=("1234",))
    assert _patch(ops, 1, add=(" 1234 ",))["rules"][0] == {
        "skill_id": 1,
        "staff_ids": ["001234"],
        "skill_name": "gray",
        "git_path": "git://gray",
        "updated_by": "000089",
        "updated_at": ops.list_rules()["rules"][0]["updated_at"],
    }


def test_matching_existing_default_staff_needs_no_force(rollout):
    db, _, _, ops, _ = rollout
    _install(db, SkillInstallationSourceKind.DEFAULT)
    assert _put(ops, ("001234",))["revision"] == 1


def test_first_put_checks_skill_before_single_table_inventory_queries(rollout):
    db, _, _, ops, _ = rollout
    _install(db, SkillInstallationSourceKind.DEFAULT)
    queries = []

    @event.listens_for(db.engine, "before_cursor_execute")
    def record_inventory_query(conn, cursor, statement, parameters, context, executemany):
        statement = statement.lower()
        if "ac_bot_skill_installation" in statement or "ac_bots" in statement:
            queries.append(statement)

    with pytest.raises(DefaultSkillAllowlistOpsError, match="LEGACY_CENTER_SKILL"):
        _put(ops, skill_id=3)
    with pytest.raises(DefaultSkillAllowlistOpsError, match="SKILL_NOT_FOUND"):
        _put(ops, skill_id=99)
    assert queries == []

    assert _put(ops, ("001234",))["revision"] == 1
    assert len(queries) == 3
    assert all(" join " not in query for query in queries)
    assert "from ac_bot_skill_installation " in queries[0]
    assert "from ac_bot_skill_installation_source " in queries[1]
    assert "from ac_bots " in queries[2]


def test_skill_validity_and_protected_config_writes(rollout):
    _, configs, _, ops, _ = rollout
    with pytest.raises(DefaultSkillAllowlistOpsError, match="LEGACY_CENTER_SKILL"):
        _put(ops, skill_id=3)
    with pytest.raises(DefaultSkillAllowlistOpsError, match="SKILL_NOT_FOUND"):
        _put(ops, skill_id=99)
    _put(ops)
    business, param = DEFAULT_SKILL_ALLOWLIST_KEY
    row = configs.get_by_biz_param(business_code=business, param_code=param, env="dev")
    service = CommonConfigService(configs)
    for attempt in (
        lambda: service.upsert_config(
            business_code=business,
            param_code=param,
            param_name=param,
            param_value={},
            env="dev",
        ),
        lambda: service.update_config(config_id=row.id, updates={"param_value": {}}),
        lambda: service.delete_config(config_id=row.id),
    ):
        with pytest.raises(ValueError, match="operator API"):
            attempt()
    assert service.list_configs(env="dev", business_code=business)["total"] == 0


def test_config_failure_leaves_installations_unchanged(rollout):
    db, configs, _, ops, repo = rollout
    _put(ops, ("1234",))
    _members(db)
    repo.flush_installations(**ADDRESS, env="dev")
    business, param = DEFAULT_SKILL_ALLOWLIST_KEY
    row = configs.get_by_biz_param(business_code=business, param_code=param, env="dev")
    configs.update_config(config_id=row.id, updates={"param_value": "{"})
    with pytest.raises(DefaultSkillAllowlistConfigError):
        repo.flush_installations(**ADDRESS, env="dev")
    assert _sources(db) == {1: ("DEFAULT", 1), 2: ("DEFAULT", 1)}


def test_operational_reader_queries_both_flags_in_one_sql_statement(rollout):
    db, configs, reads, ops, repo = rollout
    _put(ops, ("1234",))
    _members(db)
    configs.upsert_config(
        business_code="skill_installation",
        business_name=None,
        param_code="default_sync_only",
        param_name="sync",
        param_value="true",
        enable="1",
        ext_info=None,
        env="dev",
    )
    queries = []

    @event.listens_for(db.engine, "before_cursor_execute")
    def record_config_query(conn, cursor, statement, parameters, context, executemany):
        if "ac_common_config" in statement.lower():
            queries.append(statement)

    reader = BotCapabilityStateReader(
        repo,
        Mock(),
        Mock(),
        Mock(),
        InstallationReadConfig(env="dev", repository=configs),
    )
    plan = reader.synchronize_installations(bot_id="bot", owner_id="team_456", bot=BOT)
    assert plan.member_skill_ids == {1, 2}
    # The mode and policy share the optimistic read. The write transaction
    # locks and re-reads the policy before it creates any installations.
    assert len(queries) == 2
    reads.get_by_biz_param.assert_not_called()


def test_no_config_disabled_config_and_tenant_isolation(rollout):
    _, configs, _, ops, _ = rollout
    config = DefaultSkillAllowlistConfig(configs)
    assert config.load().is_allowed(1, "")
    _put(ops, ("1234",))
    assert config.load().is_allowed(1, " 001234 ")
    assert not config.load().is_allowed(1, "team_456")
    assert not config.load().is_allowed(1, None)
    with avernet_tenant_scope("other_tenant"):
        assert config.load().is_allowed(1, "")
        assert ops.list_rules() == {"rules": [], "revision": 1, "enabled": True}
    business, param = DEFAULT_SKILL_ALLOWLIST_KEY
    row = configs.get_by_biz_param(business_code=business, param_code=param, env="dev")
    configs.update_config(config_id=row.id, updates={"enable": "0", "param_value": "{"})
    assert config.load().is_allowed(1, "")


def test_read_failure_and_invalid_schema_are_fail_safe(rollout):
    _, configs, reads, ops, _ = rollout
    _put(ops)
    config = DefaultSkillAllowlistConfig(reads)
    reads.get_by_biz_param.side_effect = OSError("config store down")
    with pytest.raises(DefaultSkillAllowlistConfigError, match="Cannot read"):
        config.load()
    reads.get_by_biz_param.side_effect = None
    business, param = DEFAULT_SKILL_ALLOWLIST_KEY
    row = configs.get_by_biz_param(business_code=business, param_code=param, env="dev")
    for invalid in (
        '{"schema_version": 1, "revision": true, "tenants": {}}',
        "[]",
        '{"schema_version":1}',
    ):
        configs.update_config(config_id=row.id, updates={"param_value": invalid})
        with pytest.raises(DefaultSkillAllowlistConfigError, match="Invalid"):
            config.load()


def test_rule_does_not_change_owned_legacy_default(rollout):
    db, _, _, ops, repo = rollout
    _put(ops)
    with db.orm_session() as session:
        owned = SkillSet(
            name="owned",
            is_default=True,
            bolt_id="bot",
            user_id="team_456",
            engine_type="openclaw",
            env="dev",
        )
        session.add(owned)
        session.flush()
        session.add(SkillSetSkill(skill_set_id=owned.id, skill_id=1, env="dev"))
    assert repo.flush_installations(**ADDRESS, env="dev").member_skill_ids == {1}
    assert _sources(db) == {1: ("DEFAULT", 2)}


def test_concurrent_first_put_has_exactly_one_winner(tmp_path):
    db = CommunitySqliteDatabase(f"sqlite:///{tmp_path / 'allowlist-concurrency.db'}")
    Base.metadata.create_all(db._engine)
    with db.transactional_orm_session() as session:
        session.add(
            Skill(id=1, name="candidate", git_path="git://candidate", env="dev")
        )
    configs = CommonConfigRepository(db)
    ops = DefaultSkillAllowlistOpsService(
        configs, DefaultSkillAllowlistOpsRepository(db)
    )
    start = Barrier(2)

    def put(staff_id):
        start.wait(timeout=5)
        try:
            return _put(ops, (staff_id,))["revision"]
        except DefaultSkillAllowlistOpsError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(put, ["000001", "000002"]))
    assert 1 in results and "REVISION_CONFLICT" in results
    assert ops.list_rules()["revision"] == 1
    assert len(ops.list_rules()["rules"][0]["staff_ids"]) == 1


def test_published_center_rule_uses_resolved_skill_id_for_legacy_membership(rollout):
    db, _, _, ops, repo = rollout
    with db.orm_session() as session:
        session.add(
            Skill(
                id=4,
                name="new-center",
                git_path="center://stable",
                skill_uuid="stable",
                env="dev",
                status="PUBLISHED",
                version=2,
            )
        )
        session.flush()
        session.add(
            SkillVersion(
                skill_id=4,
                version_ordinal=2,
                status="PUBLISHED",
                sc_version_number="v2",
                sc_skill_id=104,
                sc_version_id=204,
                name="new-center",
                description="new",
                metadata_json='{"mcp_dependencies":[]}',
                published_at=datetime.now(UTC),
                created_by="1234",
                env="dev",
            )
        )
        session.add(
            SkillSetSkill(skill_set_id=1, skill_id=3, skill_uuid="stable", env="dev")
        )
    assert _put(ops, skill_id=4)["revision"] == 1
    assert repo.flush_installations(**ADDRESS, env="dev").member_skill_ids == set()
    assert repo.list_skills(**ADDRESS, set_id="1") == []
    scope = BotCapabilityScope(
        "bot", "team_456", "openclaw", ("openclaw",), "teamclaw", "dev", staff_id="1234"
    )
    snapshot = repo.read_apply_snapshot(scope=scope, platform_default_codes=frozenset())
    assert not default_delta(snapshot, False).add_skills
    with pytest.raises(
        SkillSetControlPlaneConflictError, match="DEFAULT_SKILL_OWNER_NOT_ALLOWED"
    ):
        repo.unexclude_default_skill(**ADDRESS, set_id="1", skill_id="3")


def test_apply_omits_hidden_skill_from_a_new_default_exclusion(rollout):
    db, _, _, ops, repo = rollout
    _put(ops)
    _members(db)
    scope = BotCapabilityScope(
        "bot", "team_456", "openclaw", ("openclaw",), "teamclaw", "dev", staff_id="1234"
    )
    snapshot = repo.read_apply_snapshot(scope=scope, platform_default_codes=frozenset())
    delta = default_delta(snapshot, False)
    assert delta.add_skills == {(1, 2)}
    repo.replace_apply_skill_sets(
        scope=scope,
        sets=(),
        remove_names=(),
        default_change=delta,
        platform_default_codes=frozenset(),
        mcp_catalog_entries={},
    )
    with db.orm_session() as session:
        assert default_exclusions.all_skill_exclusions(
            session, bot_id="bot", owner_id="team_456"
        ) == {(1, 2)}


def test_ordinary_membership_batch_preloads_once_and_rolls_back(rollout):
    db, _, _, ops, repo = rollout
    _put(ops)
    _members(db)
    ordinary = repo.create_set(**ADDRESS, name="ordinary", description=None)
    set_id = str(ordinary["id"])
    queries = []

    @event.listens_for(db.engine, "before_cursor_execute")
    def record_config_query(conn, cursor, statement, parameters, context, executemany):
        if "ac_common_config" in statement.lower():
            queries.append(statement)

    with pytest.raises(RuntimeError, match="abort batch"):
        with repo.skill_batch(bot_id="bot", owner_id="team_456"):
            repo.add_skill(**ADDRESS, set_id=set_id, skill_id="1")
            repo.add_skill(**ADDRESS, set_id=set_id, skill_id="1")
            raise RuntimeError("abort batch")
    assert len(queries) == 1
    assert repo.list_skills(**ADDRESS, set_id=set_id) == []


@pytest.mark.parametrize("sync_only", [False, True])
def test_refresh_rechecks_policy_after_empty_rule_and_membership_commit(
    rollout, monkeypatch, sync_only
):
    db, configs, _, ops, repo = rollout
    configs.upsert_config(
        business_code="skill_installation",
        param_code="default_sync_only",
        param_name="sync",
        param_value=str(sync_only).lower(),
        business_name=None,
        ext_info=None,
        enable="1",
        env="dev",
    )
    with db.orm_session() as session:
        session.add(SkillSetSkill(skill_set_id=1, skill_id=2, env="dev"))
    reader = BotCapabilityStateReader(
        repo,
        Mock(),
        Mock(),
        Mock(),
        InstallationReadConfig(env="dev", repository=configs),
    )
    transaction = db.transactional_orm_session
    validations = repo._validate_default_dependencies
    interleave = False

    def after_preflight(session, **kwargs):
        nonlocal interleave
        validations(session, **kwargs)
        if not kwargs["locked"]:
            interleave = True

    @contextmanager
    def commit_rollout_before_write():
        nonlocal interleave
        if interleave:
            interleave = False
            _put(ops)
            with transaction() as session:
                session.add(SkillSetSkill(skill_set_id=1, skill_id=1, env="dev"))
        with transaction() as session:
            yield session

    monkeypatch.setattr(repo, "_validate_default_dependencies", after_preflight)
    monkeypatch.setattr(db, "transactional_orm_session", commit_rollout_before_write)

    plan = reader.synchronize_installations(bot_id="bot", owner_id="team_456", bot=BOT)

    assert plan.member_skill_ids == {2}
    assert _sources(db) == {2: ("DEFAULT", 1)}
    assert ops.list_rules()["revision"] == 1


def test_restore_reads_policy_inside_the_write_transaction(rollout, monkeypatch):
    db, _, _, ops, repo = rollout
    _put(ops, ("1234",))
    _members(db)
    with db.orm_session() as session:
        default_exclusions.exclude_skill(
            session, bot_id="bot", owner_id="team_456", set_id=1, skill_id=1
        )
    mutation_session = repo._skill_mutation_session

    @contextmanager
    def narrow_policy_before_opening_write():
        _patch(ops, 1, remove=("1234",))
        with mutation_session() as session:
            yield session

    monkeypatch.setattr(
        repo, "_skill_mutation_session", narrow_policy_before_opening_write
    )
    with pytest.raises(
        SkillSetControlPlaneConflictError, match="DEFAULT_SKILL_OWNER_NOT_ALLOWED"
    ):
        repo.unexclude_default_skill(**ADDRESS, set_id="1", skill_id="1")
    assert repo.excluded_default_skill_ids(
        bot_id="bot", owner_id="team_456", set_id="1"
    ) == {1}
    assert _sources(db) == {}


@pytest.mark.parametrize("source", [SkillInstallationSourceKind.DIRECT, None])
@pytest.mark.parametrize("eligible", [False, True])
def test_exclusion_only_withdraws_recorded_default_installations(
    rollout, source, eligible
):
    db, _, _, ops, repo = rollout
    _put(ops, ("1234",) if eligible else ())
    _members(db)
    _install(db, source)
    before = _sources(db)

    result = repo.exclude_default_skill(**ADDRESS, set_id="1", skill_id="1")

    assert result.changed is eligible
    assert repo.excluded_default_skill_ids(
        bot_id="bot", owner_id="team_456", set_id="1"
    ) == ({1} if eligible else set())
    with db.orm_session() as session:
        assert skill_installations.installed_ids(
            session, bot_id="bot", owner_id="team_456", env="dev"
        ) == {1}
    assert _sources(db) == before


@pytest.mark.parametrize("source", [SkillInstallationSourceKind.DIRECT, None])
def test_hidden_default_cannot_explain_a_direct_or_unknown_installation(
    rollout, source
):
    db, _, _, ops, repo = rollout
    _put(ops)
    _members(db)
    if source is SkillInstallationSourceKind.DIRECT:
        repo.install_skill(**ADDRESS, skill_id="1")
    else:
        _install(db, None)
    ordinary = repo.create_set(**ADDRESS, name="ordinary", description=None)
    set_id = str(ordinary["id"])

    with pytest.raises(
        SkillSetControlPlaneConflictError, match="RESOURCE_DIRECT_ACTIVE"
    ):
        repo.add_skill(**ADDRESS, set_id=set_id, skill_id="1")
    assert repo.list_skills(**ADDRESS, set_id=set_id) == []
    repo.set_skill_set_active(**ADDRESS, set_id=set_id, active=True)
    repo.set_skill_set_active(**ADDRESS, set_id=set_id, active=False)
    with db.orm_session() as session:
        assert skill_installations.installed_ids(
            session, bot_id="bot", owner_id="team_456", env="dev"
        ) == {1}


def test_legacy_ordinary_membership_cannot_take_over_direct_installation(rollout):
    db, _, _, ops, repo = rollout
    _put(ops)
    _members(db)
    repo.install_skill(**ADDRESS, skill_id="1")
    ordinary = repo.create_set(**ADDRESS, name="ordinary", description=None)
    set_id = str(ordinary["id"])
    # Reproduce a membership incorrectly admitted by the old add path.
    with db.orm_session() as session:
        session.add(SkillSetSkill(skill_set_id=int(set_id), skill_id=1, env="dev"))

    repo.set_skill_set_active(**ADDRESS, set_id=set_id, active=True)
    assert _sources(db)[1] == ("DIRECT", None)
    repo.set_skill_set_active(**ADDRESS, set_id=set_id, active=False)
    repo.flush_installations(**ADDRESS, env="dev")

    assert _sources(db) == {1: ("DIRECT", None), 2: ("DEFAULT", 1)}


def test_disabled_operator_config_reports_state_and_rejects_updates(rollout):
    _, configs, _, ops, _ = rollout
    assert _put(ops)["enabled"] is True
    assert _patch(ops, 1, add=("1234",))["enabled"] is True
    business, param = DEFAULT_SKILL_ALLOWLIST_KEY
    row = configs.get_by_biz_param(business_code=business, param_code=param, env="dev")
    configs.update_config(config_id=row.id, updates={"enable": "0"})

    before = ops.list_rules()
    assert before["enabled"] is False
    for operation in ("put", "patch"):
        with pytest.raises(DefaultSkillAllowlistOpsError, match="ALLOWLIST_DISABLED"):
            ops.edit(AllowlistEdit(operation, 1, 2, ("1234",)), actor_id="89")
    assert ops.list_rules() == before
    assert ops.edit(AllowlistEdit("delete", 1, 2), actor_id="89") == {
        "revision": 3,
        "enabled": False,
        "rules": [],
    }


@pytest.fixture
def skill_auth_rollout(rollout):
    db, configs, _, ops, _ = rollout
    _put(ops, ("001234",))
    _members(db)
    with db.orm_session() as session:
        session.query(Skill).filter_by(
            id=1
        ).one().mcp_dependencies = '[{"code":"mcp.gray"}]'
        session.add(
            BotModel(
                bot_id="team-bot",
                entity_id="team_123",
                owner_id="001234",
                creator_id="001234",
                entity_type="team",
                env="dev",
                active_engine="openclaw",
            )
        )
    mcp_center = Mock()
    mcp_center.get_mcp_detail.return_value = {"accessLevel": "PUBLIC", "tools": []}
    auth = Mock()
    auth.check_mcp_permission_detail.return_value = {"has_permission": True}
    auth.apply_permission.return_value = {"success": True}
    service = SkillAuthService(
        Mock(),
        SkillSetRepository(db),
        Mock(),
        mcp_center,
        auth,
        default_skill_allowlist=DefaultSkillAllowlistConfig(configs),
        bot_repo=BotRepository(db),
        authorization=Mock(can_manage_bot=Mock(return_value=True)),
    )
    return service, auth


def test_skill_auth_resolves_bot_by_entity(skill_auth_rollout):
    service, auth = skill_auth_rollout
    assert service.check_bot_permission("team_456", "bot")["mcp_details"].keys() == {"mcp.gray"}
    auth.check_mcp_permission_detail.assert_called_once_with("1234", "mcp.gray")
    assert service.apply_bot_permission("1234", "bot")["apply_results"].keys() == {"mcp.gray"}
    assert auth.apply_permission.call_args.kwargs["staff_no"] == "1234"


@pytest.mark.parametrize("user_id", ["001234", "005678"])
def test_skill_auth_uses_team_bot_owner_for_check_and_apply(skill_auth_rollout, user_id):
    from agentclaw.community.core.skill_center.errors import McpOwnerRequiredError

    service, auth = skill_auth_rollout
    checked = service.check_bot_permission(user_id, "team-bot")
    assert checked["mcp_details"].keys() == {"mcp.gray"}
    auth.check_mcp_permission_detail.assert_called_once_with("001234", "mcp.gray")
    if user_id != "001234":
        with pytest.raises(McpOwnerRequiredError):
            service.apply_bot_permission(user_id, "team-bot")
        auth.apply_permission.assert_not_called()
        return
    applied = service.apply_bot_permission(user_id, "team-bot")
    assert applied["apply_results"].keys() == {"mcp.gray"}
    auth.apply_permission.assert_called_once_with(
        staff_no=user_id, service_code="mcp.gray", tool_list=[], is_public=True, reason=""
    )


def test_skill_auth_rejects_missing_bot(skill_auth_rollout):
    service, auth = skill_auth_rollout
    with pytest.raises(ValueError, match="No skill_set found for bot: missing-bot"):
        service.check_bot_permission("005678", "missing-bot")
    with pytest.raises(ValueError, match="No skill_set found for bot: missing-bot"):
        service.apply_bot_permission("005678", "missing-bot")
    auth.check_mcp_permission_detail.assert_not_called()
    auth.apply_permission.assert_not_called()


@pytest.mark.parametrize(
    "entity_id, user_id, peer_owner_id, allowed_staff_id, expected",
    [
        pytest.param(BOT["entity_id"], None, "1234", "1234", {1, 2}, id="scoped"),
        pytest.param(
            BOT["entity_id"], "1234", "1234", "1234", {1, 2}, id="shared-owner-allowed"
        ),
        pytest.param(
            BOT["entity_id"], "1234", "1234", "5678", {2}, id="shared-owner-filtered"
        ),
        pytest.param(
            BOT["entity_id"], "team_B", "5678", "5678", {1, 2}, id="explicit-peer"
        ),
        pytest.param(
            BOT["entity_id"], "missing", "5678", "1234", {2}, id="explicit-missing"
        ),
        pytest.param(None, "1234", "1234", "1234", {2}, id="unscoped-ambiguous"),
    ],
)
def test_skill_set_view_filters_serialized_platform_default(
    rollout, entity_id, user_id, peer_owner_id, allowed_staff_id, expected
):
    db, configs, _, ops, _ = rollout
    _put(ops, (allowed_staff_id,))
    _members(db)
    with db.orm_session() as session:
        session.add(
            BotModel(
                **(BOT | {"entity_id": "team_B", "owner_id": peer_owner_id}),
                creator_id="1234",
                entity_type="team",
            )
        )
    service = SkillSetService(
        Mock(),
        SkillSetRepository(db),
        Mock(),
        Mock(),
        Mock(),
        BotRepository(db),
        bot_id=BOT["bot_id"],
        user_id=entity_id,
        entity_id=entity_id,
        entity_type="team",
        engine_type=BOT["active_engine"],
        path_factory=Mock(),
        default_skill_allowlist=DefaultSkillAllowlistConfig(configs),
    )

    (default,) = service.get_all_skill_sets_with_skills(user_id=user_id)

    assert default["bolt_id"] == "default"
    assert {int(skill["id"]) for skill in default["skills"]} == expected
    assert default["skill_count"] == len(expected)


def test_bulk_config_reads_map_mixed_case_rows_to_requested_keys(rollout):
    _, configs, _, _, _ = rollout
    configs.create_config(
        business_code=" SKILL_INSTALLATION ",
        param_code="Default_Sync_Only",
        param_name="sync",
        param_value="true",
        business_name=None,
        ext_info=None,
        enable="1",
        env="dev",
    )
    configs.create_config(
        business_code=" SKILL_INSTALLATION ",
        param_code=" Default_Skill_Owner_Allowlist ",
        param_name="rollout",
        param_value='{"schema_version":1,"revision":3,"tenants":{}}',
        business_name=None,
        ext_info=None,
        enable="1",
        env="dev",
    )

    mode, policy = InstallationReadConfig(env="dev", repository=configs).resolve()

    assert mode is True
    assert policy.revision == 3
    assert DefaultSkillAllowlistConfig(configs).load() == policy


def test_skill_auth_isolates_two_default_bots_after_transfer(rollout, skill_auth_rollout):
    db, *_ = rollout
    service, auth = skill_auth_rollout
    with db.orm_session() as session:
        private = Skill(name="private", git_path="git://private", env="dev",
                        mcp_dependencies='[{"code":"private"}]')
        session.add(private)
        for entity, owner in [("original-creator", "true-owner"), ("peer", "other-owner")]:
            session.add(BotModel(**(BOT | {"bot_id": "default", "entity_id": entity, "owner_id": owner}),
                                 creator_id=entity, entity_type="staff"))
            row = SkillSet(name=entity, bolt_id="default", user_id=entity, env="dev",
                           engine_type="openclaw", is_builtin=True, is_default=False)
            session.add(row)
            session.flush()
            if entity == "original-creator":
                set_id = str(row.id)
                session.add(SkillSetSkill(skill_set_id=row.id, skill_id=private.id, env="dev"))
    assert service.check_bot_permission("other-owner", "default")["mcp_details"] == {}
    with pytest.raises(ValueError, match="ambiguous"):
        service.check_bot_permission("collaborator", "default")
    auth.check_mcp_permission_detail.assert_not_called()
    assert service.check_bot_permission("true-owner", "default")["mcp_details"].keys() == {"private"}
    assert service.check_skill_set_permission("collaborator", set_id)["mcp_summary"].keys() == {"private"}
    assert [c.args for c in auth.check_mcp_permission_detail.call_args_list] == [("true-owner", "private")] * 2
