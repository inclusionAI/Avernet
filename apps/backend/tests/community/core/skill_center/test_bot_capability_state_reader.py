"""The reader flushes first and answers from Installation alone."""

from __future__ import annotations

import pytest
from agentclaw.community.core.skill_center.installation_read_config import InstallationReadConfig

from agentclaw.community.api.bot_capability_state_reader import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.repository.capability_desired_state_types import (
    InstallationFlushPlan,
)
from agentclaw.community.core.skill_center.errors import LocalSkillNotFoundError
from agentclaw.community.core.skill_center.services.bot_capability_state_reader import (
    BotCapabilityStateReader,
)
from agentclaw.community.core.skills_pool.models import RegisteredSkillAsset

_BOT = {
    "id": 1,
    "bot_id": "bot-1",
    "owner_id": "owner",
    "entity_id": "entity-1",
    "active_engine": "openclaw",
    "env": "pre",
}


class _Bots:
    def __init__(self, bot: dict | None = _BOT) -> None:
        self._bot = bot
        self.lookups: list[tuple[str, str]] = []

    def get_by_id_and_owner(self, bot_id: str, owner_id: str) -> dict | None:
        self.lookups.append((bot_id, owner_id))
        return self._bot

    def list_matches_by_legacy_locator(
        self, bot_id: str, locator: str
    ) -> list[dict]:
        self.lookups.append((bot_id, locator))
        return [self._bot] if self._bot is not None else []


class _Repository:
    def __init__(self) -> None:
        self.flush_calls: list[dict] = []
        self.default_sync_calls: list[dict] = []
        self.initialization_calls: list[dict] = []
        self.mcp_reads: list[dict] = []
        self.member_reads: list[dict] = []

    def flush_installations(self, **kwargs) -> InstallationFlushPlan:
        self.flush_calls.append(kwargs)
        return InstallationFlushPlan(
            member_skill_ids=frozenset({1}),
            skills_to_install=frozenset({1}),
            skills_to_uninstall=frozenset(),
        )

    def sync_default_installations(self, **kwargs) -> InstallationFlushPlan:
        self.default_sync_calls.append(kwargs)
        return InstallationFlushPlan(
            member_skill_ids=frozenset(),
            skills_to_install=frozenset(),
            skills_to_uninstall=frozenset(),
        )

    def initialize_installations(self, **kwargs) -> InstallationFlushPlan:
        self.initialization_calls.append(kwargs)
        return InstallationFlushPlan(
            member_skill_ids=frozenset({1}),
            skills_to_install=frozenset({1}),
            skills_to_uninstall=frozenset(),
        )

    def list_installed_mcps(self, **kwargs) -> set[str]:
        # A read that beats the flush would answer from unflushed rows.
        assert self.flush_calls or self.default_sync_calls, "read reached Installation before the flush"
        self.mcp_reads.append(kwargs)
        return {"mcp.weather"}

    def list_member_skill_ids(self, **kwargs) -> frozenset[int]:
        self.member_reads.append(kwargs)
        return frozenset({1})


class _PoolSkills:
    def __init__(self) -> None:
        self.reads: list[dict] = []
        self.flush_calls_at_read: int | None = None

    def bind(self, repository: _Repository) -> "_PoolSkills":
        self._repository = repository
        return self

    def list_bot_installed_assets(self, **kwargs) -> list[RegisteredSkillAsset]:
        assert (
            self._repository.flush_calls or self._repository.default_sync_calls
        ), (
            "read reached Installation before the flush"
        )
        self.reads.append(kwargs)
        return [
            RegisteredSkillAsset(skill_id=1, name="qa", git_path="local://qa")
        ]


class _Versions:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def resolve_latest_runtime_assets(self, **kwargs):
        self.calls.append(kwargs)
        return tuple(kwargs["assets"])

    def resolve_exact_published(self, **kwargs):  # pragma: no cover - not used here
        raise AssertionError(kwargs)


def _reader(
    *, bots: _Bots | None = None, default_sync_only: bool = False
) -> tuple[BotCapabilityStateReader, _Repository, _PoolSkills, _Bots, _Versions]:
    repository = _Repository()
    pool_skills = _PoolSkills().bind(repository)
    versions = _Versions()
    bots = bots if bots is not None else _Bots()
    return (
        BotCapabilityStateReader(
            repository=repository,
            bot_repo=bots,
            pool_skills=pool_skills,
            version_resolver=versions,
            read_config=InstallationReadConfig(default_sync_only=default_sync_only),
        ),
        repository,
        pool_skills,
        bots,
        versions,
    )


_EXPECTED_FLUSH = {
    "bot_id": "bot-1",
    "owner_id": "entity-1",
    "staff_id": "owner",
    "env": "pre",
    "engine_type": "openclaw",
    "default_engine_types": ("openclaw",),
}


def test_the_implementation_satisfies_the_public_protocol():
    reader, _repository, _pool, _bots, _versions = _reader()
    assert isinstance(reader, BotCapabilityStateReaderProtocol)


@pytest.mark.parametrize("default_sync_only", [False, True])
def test_projection_snapshot_synchronizes_once_and_is_not_cached(default_sync_only):
    reader, repository, pool, bots, versions = _reader(default_sync_only=default_sync_only)
    first = reader.active_capabilities(bot_id="bot-1", owner_id="owner")
    assert first.skills[0].skill_id == 1
    assert first.installed_mcp_server_codes == frozenset({"mcp.weather"})
    assert len(repository.flush_calls) + len(repository.default_sync_calls) == 1
    assert len(pool.reads) == len(versions.calls) == len(repository.mcp_reads) == 1
    second = reader.active_capabilities(bot_id="bot-1", owner_id="owner")
    assert second == first and second is not first
    assert len(repository.flush_calls) + len(repository.default_sync_calls) == 2


def test_skill_read_flushes_then_answers_from_the_installation_join():
    reader, repository, pool_skills, bots, versions = _reader()

    assets = reader.active_skill_assets(bot_id="bot-1", owner_id="owner")

    assert repository.flush_calls == [_EXPECTED_FLUSH]
    assert pool_skills.reads == [
        {"env": "pre", "bot_id": "bot-1", "owner_id": "entity-1"}
    ]
    assert assets == (
        RegisteredSkillAsset(skill_id=1, name="qa", git_path="local://qa"),
    )
    assert bots.lookups == [("bot-1", "owner")]
    assert versions.calls == [
        {
            "env": "pre",
            "assets": (
                RegisteredSkillAsset(skill_id=1, name="qa", git_path="local://qa"),
            ),
        }
    ]


def test_mcp_read_flushes_then_answers_from_installed_codes():
    reader, repository, _pool, _bots, _versions = _reader()

    codes = reader.active_mcp_server_codes(bot_id="bot-1", owner_id="owner")

    assert repository.flush_calls == [_EXPECTED_FLUSH]
    assert repository.mcp_reads == [
        {"bot_id": "bot-1", "owner_id": "entity-1"}
    ]
    assert codes == frozenset({"mcp.weather"})


def test_a_caller_supplied_bot_row_skips_the_lookup():
    reader, repository, _pool, bots, _versions = _reader()

    reader.active_skill_assets(bot_id="bot-1", owner_id="owner", bot=_BOT)

    assert bots.lookups == []
    assert repository.flush_calls == [_EXPECTED_FLUSH]


def test_a_missing_bot_raises_before_any_flush():
    reader, repository, _pool, _bots, _versions = _reader(bots=_Bots(bot=None))

    with pytest.raises(LocalSkillNotFoundError):
        reader.active_skill_assets(bot_id="bot-1", owner_id="owner")
    with pytest.raises(LocalSkillNotFoundError):
        reader.active_mcp_server_codes(bot_id="bot-1", owner_id="owner")
    assert repository.flush_calls == []


def test_member_skill_ids_reads_the_set_membership_without_materializing():
    reader, repository, _pool, bots, _versions = _reader()

    ids = reader.member_skill_ids(bot=_BOT)

    assert bots.lookups == []
    assert repository.flush_calls == []
    assert repository.member_reads == [{
        "bot_id": "bot-1",
        "owner_id": "entity-1",
        "staff_id": "owner",
        "engine_type": "openclaw",
        "default_engine_types": ("openclaw",),
    }]
    assert ids == frozenset({1})


def test_reader_uses_default_only_sync_after_the_explicit_migration_switch():
    reader, repository, pool_skills, _bots, _versions = _reader(default_sync_only=True)

    reader.active_skill_assets(bot_id="bot-1", owner_id="owner")

    assert repository.flush_calls == []
    assert repository.default_sync_calls == [_EXPECTED_FLUSH]
    assert pool_skills.reads


def test_new_bot_initialization_always_uses_the_complete_resolver():
    reader, repository, _pool, _bots, _versions = _reader(default_sync_only=True)

    reader.initialize_installations(bot_id="bot-1", owner_id="owner")

    assert repository.initialization_calls == [_EXPECTED_FLUSH]
    assert repository.flush_calls == []
    assert repository.default_sync_calls == []


def test_default_only_mode_also_synchronizes_before_mcp_read():
    reader, repository, _pool, _bots, _versions = _reader(default_sync_only=True)
    assert reader.active_mcp_server_codes(bot_id="bot-1", owner_id="owner") == frozenset({"mcp.weather"})
    assert repository.default_sync_calls == [_EXPECTED_FLUSH]
    assert repository.flush_calls == []
