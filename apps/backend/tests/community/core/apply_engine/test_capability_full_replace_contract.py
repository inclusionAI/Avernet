"""Product-shaped contract for combined Skill and MCP full replacement."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.base import Base
from agentclaw.community.core.bot_copy.export import BotManifestExporter
from agentclaw.community.core.mcp.services.cli_defaults import default_cli_items
from agentclaw.community.core.skill_center.skill_set_apply import BotCapabilityScope
from agentclaw.community.core.apply_engine.activation_delegates import (
    DeviceActivation,
)
from agentclaw.community.core.apply_engine.context import ApplyContext
from agentclaw.community.core.apply_engine.delivery import ArcaDelivery
from agentclaw.community.core.apply_engine.materialisers.capabilities import (
    CapabilitiesMaterialiser,
)
from agentclaw.community.core.apply_engine.skill_set_apply_delegates import (
    DeviceSkillSetApply,
)
from agentclaw.community.core.skill_center.services.skill_set_management_service import (
    SkillSetManagementService,
)
from agentclaw.community.core.apply_engine.orchestrator import (
    ApplyOrchestrator,
)
from agentclaw.community.core.apply_engine.outcomes import (
    ApplyStatus,
    EntryOutcome,
)
from agentclaw.community.core.bot_config_manifest.sources.source_resolver import (
    DeclaredSourceResolver,
)
from agentclaw.community.core.apply_engine.capabilities import (
    Category,
    resolve_capabilities,
)
from agentclaw.community.core.bot_config_manifest.schema.validator import (
    validate_document,
)
from agentclaw.community.core.models.mcp import (
    BotMCPConfig,
    BotMCPInstallation,
    SkillSetMCPServer,
)
from agentclaw.community.core.models.skill import (
    BotSkillInstallation,
    SkillSet,
    SkillSetSkill,
)
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.skill import (
    SkillRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.skill_version import (
    SkillVersionRepository,
)
from agentclaw.community.core.skill_center.policies.platform_default_mcp import (
    PlatformDefaultMcpPolicy,
)
from agentclaw.community.core.skill_center.services.bot_capability_state_reader import (
    BotCapabilityStateReader,
)
from agentclaw.community.core.skill_center.services.direct_activation_service import (
    DirectActivationService,
)
from agentclaw.community.core.skill_center.services.skill_version_resolver import (
    SkillVersionResolver,
)

from ._fakes import (
    FakeSharedSkills,
    FakeManifestContent,
    FakeObjectCredentials,
    OSS_AUTH,
    OSS_BUCKET,
    EngineRig,
    build_skill_zip,
    FakeMcpConfigService,
    manifest_compiler,
    real_validator,
    seeded_object_store,
)


class _Database:
    def __init__(self, *, shared: bool = False) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            # Python's legacy sqlite mode can release a SAVEPOINT before the
            # outer transaction has begun. Exercise real UoW rollback instead.
            connect_args={
                "autocommit": False,
                **({"check_same_thread": False} if shared else {}),
            },
            **({"poolclass": StaticPool} if shared else {}),
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)

    @contextmanager
    def orm_session(self):
        with self.transactional_orm_session() as session:
            yield session

    @contextmanager
    def transactional_orm_session(self):
        session = self.sessions()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


class _Authorization:
    def can_manage_bot(self, **_kwargs) -> bool:
        return True


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def insert(self, row: dict) -> None:
        self.rows.append(row)


class _Center:
    def check_mcp_permission_detail(self, _actor_id: str, _server_code: str) -> dict:
        return {"has_permission": True, "access_level": "PUBLIC"}


class _McpConfig(FakeMcpConfigService):
    pass


class _Runtime:
    def __init__(self) -> None:
        self.scopes: list[object] = []

    async def snapshot_skill_mappings(self, **_kwargs):
        return ()

    async def project(self, *, scope, **_kwargs) -> None:
        self.scopes.append(scope)

    def resolve_plan(self, *, bot_id: str, owner_id: str, **_kwargs):
        return SimpleNamespace(
            bot_id=bot_id,
            owner_id=owner_id,
            projection=SimpleNamespace(skill_mappings=()),
        )

    async def apply_plan(self, *, scope, **_kwargs):
        self.scopes.append(scope)
        return None


class _PersistedSkillPackages:
    """Complete package writes backed by the real Skill repository."""

    def __init__(self, skills: SkillRepository) -> None:
        self._skills = skills
        self._validator = real_validator()
        self.packages: dict[str, bytes] = {}

    async def upload_local_skill(
        self, *, bot_id: str, owner_id: str, actor_id: str, package: bytes
    ) -> dict:
        validated = self._validator.validate_zip(package)
        existing = next(
            (
                asset
                for asset in self._skills.list_bot_local_assets(
                    env="dev", owner_id=owner_id, bot_id=bot_id
                )
                if asset.name == validated.name
            ),
            None,
        )
        if existing is None:
            row = self._skills.create(
                {
                    "name": validated.name,
                    "description": validated.description,
                    "git_path": f"local://{validated.name}",
                    "is_public": False,
                    "user_id": owner_id,
                    "bolt_id": bot_id,
                    "status": "PUBLISHED",
                    "source_type": "upload",
                }
            )
            operation = "created"
        else:
            row = self._skills.update(
                str(existing.skill_id),
                {"description": validated.description},
            )
            operation = "replaced"
        assert row is not None
        self.packages[validated.name] = validated.canonical_zip
        return {
            "operation": operation,
            "skill": {**row, "active": False},
            "actor_id": actor_id,
        }

    async def delete_local_skill(
        self,
        *,
        skill_id: str,
        name: str,
        bot_id: str,
        owner_id: str,
        actor_id: str,
    ) -> None:
        assert self._skills.delete_bot_local_skill(
            skill_id=skill_id, owner_id=owner_id, bot_id=bot_id
        )
        self.packages.pop(name, None)

    async def ensure_dst_local_skill_asset(
        self,
        *,
        bot_id: str,
        owner_id: str,
        actor_id: str,
        source_bot_id: str,
        source_owner_id: str,
        name: str,
    ) -> dict:
        src_rows = self._skills.list_bot_local_by_name(bot_id=source_bot_id, name=name)
        src = next(
            (r for r in src_rows if str(r.get("user_id") or "") == source_owner_id),
            None,
        )
        assert src is not None, (
            f"ensure_dst_local_skill_asset: source bot {source_bot_id!r} has "
            f"no local skill named {name!r} owned by {source_owner_id!r}"
        )
        existing = next(
            (
                asset
                for asset in self._skills.list_bot_local_assets(
                    env="dev", owner_id=owner_id, bot_id=bot_id
                )
                if asset.name == name
            ),
            None,
        )
        if existing is None:
            row = self._skills.create(
                {
                    "name": name,
                    "description": src["description"] or "",
                    "git_path": f"local://skills-local/{name}",
                    "is_public": False,
                    "user_id": owner_id,
                    "bolt_id": bot_id,
                    "status": "PUBLISHED",
                    "source_type": "upload",
                }
            )
            operation = "created"
        else:
            row = (
                self._skills.update(
                    str(existing.skill_id),
                    {"description": src["description"] or ""},
                )
                or existing
            )
            operation = "replaced"
        return {
            "operation": operation,
            "skill": {**row, "active": False},
            "actor_id": actor_id,
        }


class _PersistedSkillQuery:
    """Narrow query adapter over the same real Skill repository."""

    def __init__(self, skills: SkillRepository) -> None:
        self._skills = skills

    def resolve_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, user_id: str
    ) -> dict:
        row = self._skills.get_by_id(skill_id)
        assert row is not None
        assert str(row["bolt_id"]) == bot_id
        assert str(row["user_id"]) == owner_id == "entity-1"
        assert user_id == "owner"
        return row


def _seed(
    db: _Database,
    bots: BotRepository,
    skills: SkillRepository,
    *,
    overlap: bool,
    engine: str,
) -> int:
    """A bot with a ``dependent`` local skill, Direct MCP servers and an active ordinary set.

    With ``overlap`` the set supplies ``dependent`` and ``mcp.explicit`` too — what the document declares — so
    the apply must be refused; without it the set supplies only ``mcp.set``, and ``dependent``,
    ``mcp.explicit`` and ``mcp.omit`` are Direct.
    """
    bots.insert(
        {
            "bot_id": "bot-1",
            "bot_name": "Manifest contract",
            "owner_id": "owner",
            "owner_name": "Owner",
            "entity_id": "entity-1",
            "entity_type": "staff",
            "creator_id": "owner",
            "status": "ACTIVE",
            "active_engine": engine,
            "bot_type": "personal",
        }
    )
    dependent = skills.create(
        {
            "name": "dependent",
            "description": "old package",
            "git_path": "local://dependent",
            "is_public": False,
            "user_id": "entity-1",
            "bolt_id": "bot-1",
            "status": "PUBLISHED",
            "mcp_dependencies": [{"code": "mcp.dep"}],
        }
    )
    skill_id = int(dependent["id"])
    with db.transactional_orm_session() as session:
        skill_set = SkillSet(
            name="ordinary",
            user_id="entity-1",
            bolt_id="bot-1",
            engine_type=engine,
            is_active=True,
            env="dev",
        )
        session.add(skill_set)
        if engine == "openclaw":
            session.add(
                SkillSet(
                    name="Default",
                    user_id="",
                    bolt_id="",
                    engine_type=engine,
                    is_active=True,
                    is_default=True,
                    env="dev",
                )
            )
        session.flush()
        supplied = ["mcp.explicit"] if overlap else ["mcp.set"]
        session.add_all(
            (
                [SkillSetSkill(skill_set_id=skill_set.id, skill_id=skill_id, env="dev")]
                if overlap
                else []
            )
            + [
                SkillSetMCPServer(
                    skill_set_id=skill_set.id, server_code=code, name=code, env="dev"
                )
                for code in supplied
            ]
            + [
                BotMCPInstallation(
                    bot_id="bot-1",
                    owner_id="entity-1",
                    server_code="mcp.set",
                    env="dev",
                ),
                BotSkillInstallation(
                    bot_id="bot-1", owner_id="entity-1", skill_id=skill_id, env="dev"
                ),
                BotMCPInstallation(
                    bot_id="bot-1",
                    owner_id="entity-1",
                    server_code="mcp.explicit",
                    env="dev",
                ),
                BotMCPInstallation(
                    bot_id="bot-1",
                    owner_id="entity-1",
                    server_code="mcp.omit",
                    env="dev",
                ),
                BotMCPConfig(
                    bot_id="bot-1",
                    owner_id="entity-1",
                    server_code="mcp.dep",
                    config='{"headers":{"X-Stale":"value"}}',
                    env="dev",
                ),
            ]
        )
    return skill_id


def _context(bot: dict, *, apply_id: str | None) -> ApplyContext:
    capabilities = resolve_capabilities(
        active_engine="moltis",
        bot_type="personal",
        is_teclaw=lambda _engine: False,
    )
    return ApplyContext(
        bot_id="bot-1",
        owner_id="owner",
        actor_id="owner",
        entity_id="entity-1",
        env="dev",
        tenant="default",
        engine_type="moltis",
        bot_type="personal",
        bot=bot,
        capabilities=capabilities,
        apply_id=apply_id,
    )


def _rig(*, overlap: bool, engine: str = "moltis", cli_delivery=None):
    """The real persistence, reader and activation service behind both materialisers, and the parsed document."""
    db = _Database(shared=True)
    bots = BotRepository(db)
    skills = SkillRepository(db)
    desired = CapabilityDesiredStateRepository(db)
    original_skill_id = _seed(db, bots, skills, overlap=overlap, engine=engine)
    versions = SkillVersionResolver(SkillVersionRepository(db))
    reader = BotCapabilityStateReader(desired, bots, skills, versions)
    runtime = _Runtime()
    direct = DirectActivationService(
        desired,
        bots,
        _PersistedSkillQuery(skills),
        runtime,
        _Authorization(),
        _Audit(),
        _Center(),
        reader,
        PlatformDefaultMcpPolicy(lambda _bot_id: {}),
        MagicMock(),
    )
    activation = DeviceActivation(direct)
    uploads = _PersistedSkillPackages(skills)
    package = build_skill_zip("dependent")
    key = "skills/dependent.zip"
    objects = seeded_object_store({key: package})
    content = FakeManifestContent()
    fetcher = DeclaredSourceResolver(content, FakeObjectCredentials(), objects)
    from ._mcp_config_support import Center

    center = Center()
    management = SkillSetManagementService(
        repository=desired,
        bot_repo=bots,
        runtime=runtime,
        legacy_factory=object(),
        passport=object(),
        authorization=_Authorization(),
        audit_log_repo=_Audit(),
        mcp_center=center,
        mcp_auth=center,
        mcp_config=_McpConfig(),
        ext_info_provider=lambda _: {},
        recovery=MagicMock(),
        cli_delivery=cli_delivery,
    )
    if engine != "moltis":
        management._platform_default_mcp_policy = MagicMock()
        management._platform_default_mcp_policy.server_codes_for.return_value = (
            frozenset()
        )
    orchestrator = EngineRig(
        ApplyOrchestrator(
            {
                Category.CAPABILITIES: CapabilitiesMaterialiser(
                    uploads,
                    activation,
                    real_validator(),
                    content,
                    FakeSharedSkills(),
                    object(),
                    DeviceSkillSetApply(management),
                    center,
                    _McpConfig(),
                )
            },
            steps=ArcaDelivery(lambda: None).steps_for,
        ),
        manifest_compiler(content=content, resolver=fetcher),
        only={Category.CAPABILITIES},
    )
    digest = "sha256:" + hashlib.sha256(package).hexdigest()
    document = f"""schema_version: 1
manifest:
  skills:
    - name: dependent
      source:
        protocol: oss
        bucket: {OSS_BUCKET}
        key: {key}
        auth: {OSS_AUTH}
      digest: {digest}
  mcp:
    - server_code: mcp.explicit
      config:
        headers: {{}}
"""
    capabilities = resolve_capabilities(
        active_engine="moltis",
        bot_type="personal",
        is_teclaw=lambda _engine: False,
    )
    parsed = validate_document(document, capabilities).parsed
    if not overlap:
        parsed["manifest"]["skill_sets"] = [
            {
                "name": "ordinary",
                "is_active": True,
                "skills": [],
                "mcp": [{"server_code": "mcp.set"}],
            }
        ]
    bot = bots.get_by_id_and_owner("bot-1", "owner")
    assert bot is not None

    return db, reader, runtime, uploads, orchestrator, parsed, bot, original_skill_id


@pytest.mark.asyncio
async def test_a_declaration_that_overlaps_a_skill_set_is_refused_before_anything_is_written():
    """The set supplies the declared skill and MCP server: dry run and apply both refuse, and neither the set
    nor any Installation changes."""
    db, _reader, runtime, _uploads, orchestrator, parsed, bot, skill_id = _rig(
        overlap=True
    )
    for apply_id, dry_run in (("", True), ("apply-1", False)):
        report = await orchestrator.apply(
            _context(bot, apply_id=apply_id or None),
            parsed,
            apply_id=apply_id,
            trigger="explicit",
            started_at=datetime.now(),
            dry_run=dry_run,
        )
        assert report.status is ApplyStatus.FAILED
        failed = {
            (c.construct, e.identity)
            for c in report.categories
            for e in c.entries
            if e.outcome is EntryOutcome.FAILED
        }
        assert failed == {
            (Category.CAPABILITIES, "skills/dependent"),
            (Category.CAPABILITIES, "mcp/mcp.explicit"),
        }
    assert runtime.scopes == []
    with db.orm_session() as session:
        assert session.query(SkillSetSkill).count() == 1
        assert session.query(SkillSetMCPServer).count() == 1
        assert {row.skill_id for row in session.query(BotSkillInstallation)} == {
            skill_id
        }
        assert {row.server_code for row in session.query(BotMCPInstallation)} == {
            "mcp.explicit",
            "mcp.omit",
            "mcp.set",
        }


@pytest.mark.asyncio
async def test_combined_full_replace_dry_run_and_apply_use_real_persistence():
    """No overlap: the declaration replaces the Direct skills and MCP servers, and what the set supplies
    (``mcp.set``) is neither counted nor removed."""
    db, reader, runtime, uploads, orchestrator, parsed, bot, original_skill_id = _rig(
        overlap=False
    )

    dry_run = await orchestrator.apply(
        _context(bot, apply_id=None),
        parsed,
        apply_id="",
        trigger="explicit",
        started_at=datetime.now(),
        dry_run=True,
    )

    dry_categories = {category.construct: category for category in dry_run.categories}
    assert dry_run.status is ApplyStatus.SUCCEEDED
    assert (
        dry_categories[Category.CAPABILITIES].entries[0].outcome is EntryOutcome.UPDATED
    )
    assert dry_categories[Category.CAPABILITIES].removals == ("mcp/mcp.omit",)
    dry_dependency = next(
        entry
        for entry in dry_categories[Category.CAPABILITIES].entries
        if entry.identity == "mcp/mcp.dep"
    )
    assert dry_dependency.outcome is EntryOutcome.UPDATED
    assert runtime.scopes == []
    with db.orm_session() as session:
        assert session.query(SkillSetMCPServer).count() == 1
        assert {row.server_code for row in session.query(BotMCPInstallation)} == {
            "mcp.explicit",
            "mcp.omit",
            "mcp.set",
        }

    report = await orchestrator.apply(
        _context(bot, apply_id="apply-1"),
        parsed,
        apply_id="apply-1",
        trigger="explicit",
        started_at=datetime.now(),
    )

    categories = {category.construct: category for category in report.categories}
    assert report.status is ApplyStatus.SUCCEEDED
    assert categories[Category.CAPABILITIES].entries[0].outcome is EntryOutcome.UPDATED
    assert categories[Category.CAPABILITIES].removals == ("mcp/mcp.omit",)
    dependency = next(
        entry
        for entry in categories[Category.CAPABILITIES].entries
        if entry.identity == "mcp/mcp.dep"
    )
    assert dependency.outcome is EntryOutcome.UPDATED
    assert "Skill dependency" in (dependency.note or "")
    with db.orm_session() as session:
        assert session.query(SkillSetMCPServer).count() == 1, "the set is untouched"
        assert {row.skill_id for row in session.query(BotSkillInstallation)} == {
            original_skill_id
        }
        assert {row.server_code for row in session.query(BotMCPInstallation)} == {
            "mcp.explicit",
            "mcp.set",
        }
        overrides = session.query(BotMCPConfig).all()
        assert [row.server_code for row in overrides] == ["mcp.explicit"]
        assert json.loads(overrides[0].config) == {"headers": {}}
    assets = reader.active_skill_assets(bot_id="bot-1", owner_id="owner", bot=bot)
    derived = {
        str(dependency["code"])
        for asset in assets
        for dependency in asset.mcp_dependencies
    }
    assert reader.active_mcp_server_codes(
        bot_id="bot-1", owner_id="owner", bot=bot
    ) | derived == {"mcp.explicit", "mcp.set", "mcp.dep"}
    assert uploads.packages.keys() == {"dependent"}
    assert runtime.scopes


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [False, True])
async def test_manifest_market_cli_replace_checks_current_set_before_deleting_it(
    active,
):
    from unittest.mock import AsyncMock

    delivery = SimpleNamespace(
        committed=AsyncMock(), probe_draft=AsyncMock(), signal=lambda *_: None
    )
    db, _, _, _, orchestrator, _, bot, _ = _rig(
        overlap=False,
        engine="openclaw",
        cli_delivery=delivery,
    )
    repository = CapabilityDesiredStateRepository(db)
    ctx = replace(_context(bot, apply_id="apply-cli"), engine_type="openclaw")
    caps = resolve_capabilities(
        active_engine="openclaw", bot_type="personal", is_teclaw=lambda _: False
    )

    async def apply(target, *, dry_run=False):
        document = (
            target
            if isinstance(target, str)
            else yaml.safe_dump(
                {
                    "schema_version": 1,
                    "manifest": {"capabilities": target},
                }
            )
        )
        parsed = validate_document(document, caps).parsed
        return await orchestrator.apply(
            ctx,
            parsed,
            apply_id=ctx.apply_id,
            trigger="explicit",
            started_at=datetime.now(),
            dry_run=dry_run,
        )

    target = {
        "clis": [{"cli_code": "direct-cli"}],
        "skill_sets": [
            {
                "name": "market-tools",
                "is_active": active,
                "skills": [],
                "mcp": [],
                "clis": [{"cli_code": "set-cli"}],
            }
        ],
    }

    def installed():
        from agentclaw.community.core.mcp.services.cli_defaults import cli_set_scope

        return repository.list_managed_cli_codes(
            scope=cli_set_scope(bot), bot_pk=bot["id"]
        )

    duplicate = await apply(
        {
            **target,
            "clis": [{"cli_code": "set-cli"}],
        }
    )
    assert duplicate.status is ApplyStatus.FAILED
    assert installed() == set()

    preview = await apply(target, dry_run=True)
    assert preview.status is ApplyStatus.SUCCEEDED, [
        (e.identity, e.reason) for c in preview.categories for e in c.entries
    ]
    assert installed() == set()
    delivery.committed.assert_not_awaited()

    from agentclaw.community.core.acli_clis.errors import AcliBotNotRunningError

    delivery.probe_draft.side_effect = AcliBotNotRunningError("not_running", "offline")
    assert (await apply(target)).status is ApplyStatus.FAILED
    assert installed() == set()
    delivery.committed.assert_not_awaited()
    delivery.probe_draft.side_effect = None

    assert (await apply(target)).status is ApplyStatus.SUCCEEDED
    assert installed() == ({"direct-cli", "set-cli"} if active else {"direct-cli"})
    delivery.committed.assert_awaited_once()
    assert (await apply(target)).status is ApplyStatus.SUCCEEDED
    delivery.committed.assert_awaited_once()

    conflict = await apply({"clis": [{"cli_code": "set-cli"}]})
    assert conflict.status is ApplyStatus.FAILED
    assert any(
        "APPLY_SET_SUPPLIED" in (entry.reason or "")
        for category in conflict.categories
        for entry in category.entries
    )
    assert "direct-cli" in installed()

    def snapshot():
        return repository.read_apply_snapshot(
            scope=BotCapabilityScope(
                "bot-1",
                "entity-1",
                "openclaw",
                ("openclaw",),
                "teamclaw",
                "dev",
                frozenset(default_cli_items(bot)),
            ),
            platform_default_codes=frozenset(),
        )

    exported = (
        BotManifestExporter()
        .render(
            source=bot,
            owner_id="owner",
            script_body="",
            render_screen_rows=(),
            skill_snapshot=snapshot(),
        )
        .document
    )

    same_set_without_clis = {
        "clis": [],
        "skill_sets": [
            {"name": "market-tools", "is_active": active, "skills": [], "mcp": []}
        ],
    }
    cleared = await apply(same_set_without_clis)
    assert cleared.status is ApplyStatus.SUCCEEDED
    assert installed() == set()
    assert [group.cli_codes for group in snapshot().sets if not group.is_default] == [
        ()
    ]
    assert "clis/direct-cli" in cleared.categories[0].removals

    assert (await apply(exported)).status is ApplyStatus.SUCCEEDED
    assert snapshot().direct_cli_codes == {"direct-cli"}
    assert [
        (group.name, group.is_active, group.cli_codes)
        for group in snapshot().sets
        if not group.is_default
    ] == [
        ("market-tools", active, ("set-cli",)),
    ]

    preserved = snapshot()
    untouched = await apply({})
    assert untouched.status is ApplyStatus.SUCCEEDED
    assert untouched.categories == ()
    assert snapshot() == preserved

    cleared = await apply({"skills": [], "mcp": [], "skill_sets": [], "clis": []})
    assert cleared.status is ApplyStatus.SUCCEEDED
    assert installed() == set()
    assert {"clis/direct-cli", "skill_sets/market-tools"} <= set(
        cleared.categories[0].removals
    )
