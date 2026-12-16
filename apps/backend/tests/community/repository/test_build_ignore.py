"""Real database coverage for build-rule isolation and atomic updates."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def repo(tmp_path):
    from agentclaw.community.core.repository.implementations.build_ignore import (
        BuildIgnoreRepository,
    )
    from agentclaw.community.core.service_bot.repository.build_ignore import (
        BuildIgnoreModel,
    )

    engine = create_engine(f"sqlite:///{tmp_path / 'rules.db'}")
    BuildIgnoreModel.__table__.create(engine)
    factory = sessionmaker(engine)

    class DB:
        @contextmanager
        def orm_session(self):
            with factory.begin() as session:
                yield session

    return BuildIgnoreRepository(DB())


KEY = dict(env="dev", entity_id="entity", bot_id="bot", engine_type="openclaw")


def test_idempotent_changes_and_isolation(repo):
    assert repo.get(**KEY) is None
    first, changed = repo.change(
        **KEY, operation="add", path="workspace/bin", modifier="owner"
    )
    assert (first.paths, first.revision, changed) == (("workspace/bin",), 1, True)
    again, changed = repo.change(
        **KEY, operation="add", path="workspace/bin", modifier="owner"
    )
    assert (again.revision, changed) == (1, False)
    for field in KEY:
        assert repo.get(**{**KEY, field: "different"}) is None
    empty, changed = repo.change(
        **KEY, operation="remove", path="workspace/bin", modifier="owner"
    )
    assert (empty.paths, empty.revision, changed) == ((), 2, True)
    assert repo.get(**KEY).revision == 2


def test_concurrent_first_writes_do_not_lose_rules(repo):
    def add(index):
        return repo.change(
            **KEY, operation="add", path=f"workspace/{index}", modifier="owner"
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(add, range(8)))
    record = repo.get(**KEY)
    assert set(record.paths) == {f"workspace/{i}" for i in range(8)}
    assert record.revision == 8


def test_concurrent_add_and_remove_preserve_other_rules(repo):
    from threading import Barrier

    for index in range(4):
        repo.change(**KEY, operation="add", path=f"old/{index}", modifier="owner")
    start = Barrier(4)

    def change(index):
        start.wait(timeout=5)
        operation = "remove" if index < 2 else "add"
        path = f"old/{index}" if index < 2 else f"new/{index}"
        return repo.change(**KEY, operation=operation, path=path, modifier="owner")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(change, range(4)))
    assert all(changed for _, changed in results)
    record = repo.get(**KEY)
    assert set(record.paths) == {"old/2", "old/3", "new/2", "new/3"}
    assert record.revision == 8


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/home/admin/bin",
        "../bin",
        "a/../b",
        "a//b",
        "a\nb",
        "a*b",
        "a?b",
        "#x",
        "!x",
        "a\\b",
    ],
)
def test_rejects_non_literal_paths(path):
    from agentclaw.community.kernel.build_ignore import (
        normalize_build_ignore_path,
        BuildIgnoreError,
    )

    with pytest.raises(BuildIgnoreError):
        normalize_build_ignore_path(path)


def test_normalizes_relative_paths():
    from agentclaw.community.kernel.build_ignore import normalize_build_ignore_path

    assert (
        normalize_build_ignore_path("././workspace/中文 空格/") == "workspace/中文 空格"
    )


def test_tenants_cannot_read_or_mutate_each_others_rules(repo):
    from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

    with avernet_tenant_scope("alpha"):
        repo.change(**KEY, operation="add", path="alpha", modifier="a")
    with avernet_tenant_scope("beta"):
        assert repo.get(**KEY) is None
        repo.change(**KEY, operation="add", path="beta", modifier="b")
        assert repo.get(**KEY).paths == ("beta",)
    with avernet_tenant_scope("alpha"):
        assert repo.get(**KEY).paths == ("alpha",)


def test_missing_remove_and_invalid_operation(repo):
    from agentclaw.community.kernel.build_ignore import BuildIgnoreError

    config, changed = repo.change(
        **KEY, operation="remove", path="absent", modifier="a"
    )
    assert (config.revision, changed) == (0, False)
    with pytest.raises(BuildIgnoreError, match="invalid_operation"):
        repo.change(**KEY, operation="replace", path="x", modifier="a")


def test_size_limit_is_atomic(repo, monkeypatch):
    from agentclaw.community.core.repository.implementations import build_ignore
    from agentclaw.community.kernel.build_ignore import BuildIgnoreError

    monkeypatch.setattr(build_ignore, "MAX_RULE_BYTES", 4)
    with pytest.raises(BuildIgnoreError, match="ignore_rules_too_large"):
        repo.change(**KEY, operation="add", path="large", modifier="a")
    assert repo.get(**KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("active_engine", ["aicoding", "claude_code"])
async def test_coding_editor_count_and_build_share_template_and_rules(repo, active_engine):
    """Start from a repository projection, not a pre-enriched BotService result."""
    from unittest.mock import Mock

    from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
    from agentclaw.community.core.service_bot.services.build_ignore_service import BuildIgnoreService
    from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
    from agentclaw.community.core.workspace.engines import create_engine_sandbox_registry
    from agentclaw.community.kernel.build_ignore import BuildIgnoreCommand, BuildIgnoreQuery
    from agentclaw.community.kernel.file_count import FileCountQuery
    from agentclaw.community.plugin_api.models import BotModel

    row = BotModel(bot_id="bot", entity_id="entity", active_engine=active_engine,
                   template_type="normalCC", bot_type="service", owner_id="owner")
    bot = BotRepository._to_caller_identity_dict(row)
    assert "template_config" not in bot
    bots = Mock(get_by_id_and_entity=Mock(return_value=bot))
    registry = create_engine_sandbox_registry(Mock())
    template = Mock(return_value={
        "engine_form": "aicoding",
        "backend_repo": [{"repo_url": "https://example.test/team/source.git"}],
    })
    editor = BuildIgnoreService(bots, Mock(), repo, registry, "dev", template, Mock())
    counter = FileCountService(bots, Mock(), Mock(), Mock(), Mock(), "dev", repo, registry, template)
    key = {**KEY, "engine_type": "aicoding"}
    legacy = {**KEY, "engine_type": "claude_code"}
    repo.change(**legacy, operation="add", path="workspace/old", modifier="owner")
    expected = ["workspace/old"] if active_engine == "claude_code" else []
    ui = await editor.query(BuildIgnoreQuery("bot", "entity", "r"), "owner", is_admin=True)
    assert ui["engine_type"] == "aicoding"
    assert ui["paths"] == expected
    assert "workspace/source" in ui["default_excludes"]
    query = FileCountQuery("bot", "entity", "draft", "workspace", "r", "effective")
    before = await counter._policy(query, bot)
    assert list(before.paths) == expected
    assert "workspace/source" in before.build_policy.additional_excludes
    for operation, path in [("add", "workspace/new"), ("remove", "workspace/old"), ("remove", "workspace/new")]:
        updated = await editor.change(BuildIgnoreCommand("bot", "entity", "r", operation, path),
                                      "owner", is_admin=True)
        if operation == "add":
            expected.append(path)
        elif path in expected:
            expected.remove(path)
        assert updated["paths"] == expected
        policy = await counter._policy(query, bot)
        assert policy.build_policy.engine_type == "aicoding"
        assert list(policy.paths) == expected == list(repo.get(**key).paths)
    assert repo.get(**legacy).paths == ("workspace/old",)
    assert "template_config" not in bot
