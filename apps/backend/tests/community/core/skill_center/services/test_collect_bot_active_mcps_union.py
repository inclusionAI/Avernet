"""collect_bot_active_mcps = default policy ∪ installed, over a real DB."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.base import Base
from agentclaw.community.core.config_compose.models import ComposeRequest
from agentclaw.community.core.config_compose.services.config_composer import ConfigComposer
from agentclaw.community.core.config_compose.services.mcporter_composer import McporterComposer
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.core.models.mcp import BotMCPInstallation, SkillSetMCPServer
from agentclaw.community.core.models.skill import BotSkillInstallation, Skill, SkillSet
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)
from agentclaw.community.core.repository.implementations.skill_center.skill import (
    SkillRepository,
    SkillSetRepository,
)
from agentclaw.community.core.skill_center.installation_read_config import InstallationReadConfig
from agentclaw.community.core.skill_center.orm import DefaultSkillsetMcpExclusion
from agentclaw.community.core.skill_center.services.bot_capability_state_reader import (
    BotCapabilityStateReader,
)
from agentclaw.community.core.skill_center.services.skill_set_service import (
    SkillSetService,
)
from agentclaw.community.kernel.bot_config import StoreRef
from tests.community.core.config_compose.test_collector import _collector
from tests.community.skill_version_fakes import PassthroughSkillVersionResolver

pytestmark = pytest.mark.unit

# ``moltis`` carries no static engine defaults, so the union's halves stay
# visible: what appears is exactly Default-Set rows and Installation rows.
_ENGINE = "moltis"


class _Database:
    def __init__(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        with self.sessions.begin() as session:
            if session.query(BotModel).filter_by(bot_id="bot", entity_id="owner", env="dev").first() is None:
                session.add(BotModel(bot_id="bot", entity_id="owner", owner_id="owner", entity_type="staff", creator_id="owner", env="dev"))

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


class _Bots:
    def get_by_id_and_owner(self, bot_id: str, owner_id: str) -> dict:
        return {
            "id": 1,
            "bot_id": bot_id,
            "owner_id": owner_id,
            "entity_id": owner_id,
            "env": "dev",
            "active_engine": _ENGINE,
        }

    def list_matches_by_legacy_locator(self, bot_id: str, locator: str) -> list[dict]:
        return [self.get_by_id_and_owner(bot_id, locator)]


def _service(
    db: _Database, tmp_path, *, ext_info_provider=None, repository=None,
    default_sync_only=False,
) -> SkillSetService:
    skills = SkillRepository(db)
    return SkillSetService(
        skill_repo=skills,
        skill_set_repo=SkillSetRepository(db),
        mcp_center=MagicMock(),
        mcp_config_service=MagicMock(),
        skill_service=MagicMock(),
        bot_repo=MagicMock(),
        skills_dir=tmp_path / "skills",
        repo_dir=tmp_path / "skills-repo",
        local_dir=tmp_path / "skills-local",
        entity_id="owner",
        bot_id="bot",
        engine_type=_ENGINE,
        ext_info_provider=ext_info_provider,
        path_factory=MagicMock(),
        reader=BotCapabilityStateReader(
            repository=repository if repository is not None else CapabilityDesiredStateRepository(db),
            bot_repo=_Bots(),
            pool_skills=skills,
            version_resolver=PassthroughSkillVersionResolver(),
            read_config=InstallationReadConfig(default_sync_only=default_sync_only),
        ),
    )


def test_an_ordinary_sets_mcp_arrives_through_installation(tmp_path):
    """An active ordinary Set's MCP is not walked — the flush installs it, the
    reader answers it, and its metadata comes from the membership row."""
    db = _Database()
    with db.transactional_orm_session() as session:
        ordinary = SkillSet(
            name="tools",
            user_id="owner",
            bolt_id="bot",
            engine_type=_ENGINE,
            is_active=True,
            env="dev",
        )
        session.add(ordinary)
        session.flush()
        session.add(
            SkillSetMCPServer(
                skill_set_id=ordinary.id,
                server_code="mcp.weather",
                name="Weather",
                env="dev",
            )
        )

    result = _service(db, tmp_path).collect_bot_active_mcps(
        entity_id="owner", bot_id="bot", user_id="owner"
    )

    assert [(m["server_code"], m["name"]) for m in result] == [
        ("mcp.weather", "Weather")
    ]
    with db.orm_session() as session:
        assert [
            row.server_code for row in session.query(BotMCPInstallation).all()
        ] == ["mcp.weather"]


def test_an_excluded_default_mcp_is_absent_from_the_union(tmp_path):
    """Exclusion silences both halves: the Default projection filters it and
    the flush never installs it."""
    db = _Database()
    with db.transactional_orm_session() as session:
        default_set = SkillSet(
            name="defaults",
            user_id="owner",
            bolt_id="bot",
            engine_type=_ENGINE,
            is_default=True,
            is_active=True,
            env="dev",
        )
        session.add(default_set)
        session.flush()
        session.add_all(
            [
                SkillSetMCPServer(
                    skill_set_id=default_set.id,
                    server_code="mcp.included",
                    name="Included",
                    env="dev",
                ),
                SkillSetMCPServer(
                    skill_set_id=default_set.id,
                    server_code="mcp.excluded",
                    name="Excluded",
                    env="dev",
                ),
                DefaultSkillsetMcpExclusion(
                    user_id="owner",
                    bot_id="bot",
                    skill_set_id=int(default_set.id),
                    server_code="mcp.excluded",
                ),
            ]
        )

    result = _service(db, tmp_path).collect_bot_active_mcps(
        entity_id="owner", bot_id="bot", user_id="owner"
    )

    assert [m["server_code"] for m in result] == ["mcp.included"]
    with db.orm_session() as session:
        assert [
            row.server_code for row in session.query(BotMCPInstallation).all()
        ] == ["mcp.included"]


def test_a_direct_installation_appears_with_minimal_metadata(tmp_path):
    """A directly installed MCP has no membership row anywhere; the union
    still answers it, minimally shaped."""
    db = _Database()
    with db.transactional_orm_session() as session:
        session.add(
            BotMCPInstallation(
                bot_id="bot",
                owner_id="owner",
                server_code="mcp.direct",
                env="dev",
            )
        )

    result = _service(db, tmp_path).collect_bot_active_mcps(
        entity_id="owner", bot_id="bot", user_id="owner"
    )

    assert result == [
        {
            "id": None,
            "server_code": "mcp.direct",
            "name": "mcp.direct",
            "description": "",
            "icon": None,
            "status": "ONLINE",
            "is_default": False,
        }
    ]


def test_an_installed_skills_mcp_dependency_is_effective_without_mcp_installation(
    tmp_path,
):
    """Skill Installation supplies its declared MCP dependency without turning
    that derived supply into an explicit MCP Installation fact."""
    db = _Database()
    with db.transactional_orm_session() as session:
        skill = Skill(
            name="weather-skill",
            git_path="git://team/weather-skill",
            mcp_dependencies='["mcp.weather"]',
            env="dev",
        )
        session.add(skill)
        session.flush()
        session.add(
            BotSkillInstallation(
                bot_id="bot",
                owner_id="owner",
                skill_id=skill.id,
                env="dev",
            )
        )

    result = _service(db, tmp_path).collect_bot_active_mcps(
        entity_id="owner", bot_id="bot", user_id="owner"
    )

    assert [entry["server_code"] for entry in result] == ["mcp.weather"]
    with db.orm_session() as session:
        assert session.query(BotMCPInstallation).all() == []


def test_strict_runtime_policy_context_propagates_provider_failure(tmp_path):
    db = _Database()

    def broken_provider(_bot_id: str):
        raise RuntimeError("template policy unavailable")

    service = _service(db, tmp_path, ext_info_provider=broken_provider)

    with pytest.raises(RuntimeError, match="template policy unavailable"):
        service.collect_bot_active_mcps(
            entity_id="owner",
            bot_id="bot",
            user_id="owner",
            strict_policy_context=True,
        )


def test_strict_runtime_policy_context_propagates_template_lookup_failure(tmp_path):
    db = _Database()
    service = _service(db, tmp_path, ext_info_provider=lambda _bot_id: None)
    service._bot_repo.get_by_id_and_entity.side_effect = RuntimeError(
        "bot repository unavailable"
    )

    with pytest.raises(RuntimeError, match="bot repository unavailable"):
        service.collect_bot_active_mcps(
            entity_id="owner",
            bot_id="bot",
            user_id="owner",
            strict_policy_context=True,
        )


def test_display_read_still_degrades_when_template_lookup_fails(tmp_path):
    db = _Database()
    service = _service(db, tmp_path, ext_info_provider=lambda _bot_id: None)
    service._bot_repo.get_by_id_and_entity.side_effect = RuntimeError(
        "bot repository unavailable"
    )

    assert service.collect_bot_active_mcps(
        entity_id="owner",
        bot_id="bot",
        user_id="owner",
    ) == []


def test_stateless_provider_resolves_template_for_the_requested_entity(tmp_path):
    db = _Database()
    service = _service(db, tmp_path, ext_info_provider=lambda _bot_id: None)
    # The global BotMCPProvider is constructed without a bound entity. Even a
    # scoped provider must use the requested entity rather than stale state.
    service.entity_id = "different-entity"
    service._bot_repo.get_by_id_and_entity.return_value = {"template_type": "custom"}

    service.collect_bot_active_mcps(
        entity_id="owner",
        bot_id="bot",
        user_id="owner",
        strict_policy_context=True,
    )

    service._bot_repo.get_by_id_and_entity.assert_called_with("bot", "owner")


@pytest.mark.parametrize("sync_method", ["flush_installations", "sync_default_installations"])
def test_standalone_syncs_once_per_call_and_retains_snapshot_and_fenced_reads(tmp_path, sync_method):
    db = _Database()
    repository = CapabilityDesiredStateRepository(db)
    service = _service(
        db, tmp_path, repository=repository,
        default_sync_only=sync_method == "sync_default_installations",
    )
    address = {"entity_id": "owner", "bot_id": "bot", "user_id": "owner"}
    bot = _Bots().get_by_id_and_owner("bot", "owner")
    with db.transactional_orm_session() as session:
        skill = Skill(
            name="weather", git_path="git://team/weather",
            mcp_dependencies='["z.weather"]', env="dev",
        )
        session.add(skill)
        session.flush()
        session.add(BotSkillInstallation(bot_id="bot", owner_id="owner", skill_id=skill.id, env="dev"))

    with (
        patch.object(repository, "flush_installations", wraps=repository.flush_installations) as full_sync,
        patch.object(
            repository, "sync_default_installations", wraps=repository.sync_default_installations,
        ) as default_sync,
    ):
        sync, other_sync = (
            (full_sync, default_sync) if sync_method == "flush_installations"
            else (default_sync, full_sync)
        )
        initial = service.collect_bot_active_mcps(**address)
        assert [entry["server_code"] for entry in initial] == ["z.weather"]
        sync.assert_called_once()
        snapshot = service._reader.active_capabilities(bot_id="bot", owner_id="owner", synchronize=False)

        with db.transactional_orm_session() as session:
            session.add(BotMCPInstallation(
                bot_id="bot", owner_id="owner", server_code="a.direct", env="dev",
            ))

        assert service.collect_bot_active_mcps(**address, capability_snapshot=snapshot) == initial
        for foreign_snapshot in (
            replace(snapshot, bot_id="another-bot"),
            replace(snapshot, owner_id="another-entity"),
        ):
            with pytest.raises(ValueError, match="Capability snapshot belongs to a different Bot"):
                service.collect_bot_active_mcps(**address, capability_snapshot=foreign_snapshot)
        sync.assert_called_once()
        committed = service.collect_bot_active_mcps(**address, committed_bot=bot)
        assert [entry["server_code"] for entry in committed] == ["a.direct", "z.weather"]
        sync.assert_called_once()

        assert service.collect_bot_active_mcps(**address) == committed
        assert sync.call_count == 2
        other_sync.assert_not_called()


def test_entity_lookup_falls_back_to_current_owner_and_keeps_stable_address(tmp_path):
    db = _Database()
    repository = CapabilityDesiredStateRepository(db)
    service = _service(db, tmp_path, repository=repository)
    bot = {**_Bots().get_by_id_and_owner("bot", "owner"), "owner_id": "new-owner"}
    service._bot_repo.get_by_id_and_entity.return_value = bot
    with db.transactional_orm_session() as session:
        session.add(BotMCPInstallation(
            bot_id="bot", owner_id="owner", server_code="mcp.direct", env="dev",
        ))
    with (
        patch.object(service._reader._bot_repo, "list_matches_by_legacy_locator", return_value=[]) as legacy,
        patch.object(repository, "flush_installations", wraps=repository.flush_installations) as sync,
    ):
        result = service.collect_bot_active_mcps("owner", "bot", "owner")

    assert [entry["server_code"] for entry in result] == ["mcp.direct"]
    service._bot_repo.get_by_id_and_entity.assert_called_with("bot", "owner")
    legacy.assert_called_once_with("bot", "owner")
    assert sync.call_args.kwargs["staff_id"] == "new-owner"
    assert sync.call_args.kwargs["owner_id"] == "owner"
    sync.assert_called_once()


def test_missing_bot_keeps_default_policy_without_synchronizing(tmp_path, monkeypatch):
    db = _Database()
    repository = CapabilityDesiredStateRepository(db)
    service = _service(db, tmp_path, repository=repository)
    service._bot_repo.get_by_id_and_entity.return_value = None
    monkeypatch.setattr(
        "agentclaw.community.core.skill_center.services.skill_set_mcps.get_default_mcp_servers",
        lambda *args, **kwargs: [{"server_code": "mcp.platform-default"}],
    )
    with (
        patch.object(service._reader._bot_repo, "list_matches_by_legacy_locator", return_value=[]),
        patch.object(repository, "flush_installations", wraps=repository.flush_installations) as sync,
    ):
        result = service.collect_bot_active_mcps("owner", "missing", "owner")

    assert [entry["server_code"] for entry in result] == ["mcp.platform-default"]
    sync.assert_not_called()


def test_skill_only_compose_matches_complete_artifact_with_precollected_mcps(tmp_path, monkeypatch):
    db = _Database()
    service = _service(db, tmp_path, ext_info_provider=lambda _: None)
    service._bot_repo.get_by_id_and_entity.return_value = {"template_type": "custom"}
    monkeypatch.setattr(
        "agentclaw.community.core.skill_center.services.skill_set_mcps.get_default_mcp_servers",
        lambda *args, **kwargs: [],
    )
    with db.transactional_orm_session() as session:
        session.add(BotMCPInstallation(
            bot_id="bot", owner_id="owner", server_code="a.direct", env="dev",
        ))
        skill = Skill(
            name="weather", git_path="git://team/weather",
            mcp_dependencies='["z.weather"]', env="dev",
        )
        session.add(skill)
        session.flush()
        session.add(BotSkillInstallation(bot_id="bot", owner_id="owner", skill_id=skill.id, env="dev"))

    service.mcp_center.get_mcp_detail.side_effect = lambda code: {
        "runMode": "REMOTE",
        "endpoints": [{
            "env": "PROD",
            "networkType": "INTERNET",
            "transportProtocol": "STREAMABLE_HTTP",
            "url": f"https://mcp.example.com/{code}",
        }],
    }
    mcp_config = MagicMock()
    mcp_config.get_bot_override.return_value = None
    mcp_config.get_user_unified_config.return_value = {}
    mcp_config.build_mcp_sync_payload.return_value = (
        "", {"X-Fixture": "skill-only"}, "PROD", "http",
    )
    composer = ConfigComposer(
        mcporter_composer=McporterComposer(),
        collector=_collector(skill_set_service=service, mcp_config_service=mcp_config),
        stores={
            "skill-repo": StoreRef(type="oss", bucket="fixture", base="skills"),
            "bot-data": StoreRef(type="oss", bucket="fixture", base="bots"),
        },
    )
    request = {
        "entity_id": "owner", "bot_id": "bot", "user_id": "owner", "engine_type": "teclaw",
        "desired_skills": ({"name": "weather", "git_path": "git://team/weather"},),
    }
    precollected_mcps = (
        {"server_code": "a.direct", "name": "a.direct"},
        {"server_code": "z.weather", "name": "z.weather"},
        # ``collect_bot_active_mcps`` always carries the platform HITL entry;
        # a precollected set must mirror that source.
        {"server_code": "hitl", "name": "HITL"},
    )

    artifact = composer.compose(ComposeRequest(**request))
    expected = composer.compose(ComposeRequest(**request, effective_mcps=precollected_mcps))

    assert artifact.to_dict() == expected.to_dict()
    assert [skill.name for skill in artifact.skills] == ["weather"]
    assert [server.server_code for server in artifact.mcp.servers] == ["a.direct", "z.weather", "hitl"]
