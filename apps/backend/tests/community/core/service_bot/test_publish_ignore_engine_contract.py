"""Cross-component contract: Backend transport to real Engine DI and filesystem.

Only device discovery and HTTP transport are local test doubles. Engine
runtime identity, replay journal and atomic file mutation execute unchanged.
"""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.kernel.publish_ignore import PublishIgnoreCommand
from agentclaw.community.plugins.community.publish_ignore_runtime import HttpPublishIgnoreRuntime


@pytest.fixture
def contract(tmp_path, monkeypatch):
    repository = Path(__file__).resolve().parents[6]
    monkeypatch.syspath_prepend(str(repository / "engine/adapter/src"))
    from engine.community.api.bot.router import router
    from engine.community.di.publish_ignore_config import PublishIgnoreModule
    from engine.community.plugins import publish_ignore
    from engine.community.shared.credentials import CredentialsService

    monkeypatch.delenv("SERVICE_BOT_PUBLISH_IGNORE_SIGNING_KEY", raising=False)
    monkeypatch.delenv("SERVICE_BOT_PUBLISH_IGNORE_VERIFY_KEY", raising=False)
    ignore = tmp_path / "ignore"
    monkeypatch.setattr(publish_ignore, "IGNORE_FILE", ignore)
    credentials = tmp_path / "credentials"
    credentials.write_text("BOT_ID=bot\nENTITY_ID=entity\nVERSION=V3\nSTAGE=online\n")
    credentials_service = CredentialsService(credentials)
    monkeypatch.setattr(publish_ignore, "get_credentials_service", lambda: credentials_service)
    app = FastAPI()
    app.include_router(router)
    attach_injector(app, Injector([PublishIgnoreModule()]))
    client = TestClient(app)
    captured = []

    class DeviceTransport:
        async def invoke(self, conn, method, endpoint, *, body=None, params=None, timeout):
            assert conn["device_uuid"] == "replica-a"
            assert conn["binding_id"] == 44
            captured.append(params if method == "GET" else body)
            response = client.request(method, endpoint, json=body, params=params)
            response.raise_for_status()
            return response.json()

    class ArcaHttp:
        def get(self, url, *, params, headers, timeout):
            assert url == "https://device.example/api/bot/publish-ignore"
            captured.append(params)
            return client.get("/api/bot/publish-ignore", params=params)

        def post(self, url, *, json, headers, timeout):
            endpoint = url.removeprefix("https://device.example")
            assert endpoint in {"/api/bot/publish-ignore", "/api/bot/publish-symlinks", "/api/bot/publish-draft-paths"}
            captured.append(json)
            return client.post(endpoint, json=json)

    baas = Mock(list_devices_by_bot_uuid=Mock(return_value=[{"uuid": "replica-a"}]))
    resolver = Mock(resolve_for_binding_invoke=Mock(return_value=NS(conn_info={
        "url": "https://device.example", "headers": {}, "binding_id": 44, "device_uuid": "replica-a",
    })))
    runtime = HttpPublishIgnoreRuntime(baas, resolver, DeviceTransport(), ArcaHttp())
    binding = NS(id=44, device_provider="baas", device_id="runtime-binding")
    command = PublishIgnoreCommand("bot", "entity", "online", "add", "workspace/cache", "parent-request")
    return NS(runtime=runtime, binding=binding, command=command, client=client,
              captured=captured, ignore=ignore, credentials=credentials)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("stage,version", [("online", ""), ("verify", "V4"), ("draft", "")])
async def test_add_remove_without_keys_across_real_engine(contract, provider, stage, version):
    ctx = contract
    ctx.command = replace(ctx.command, stage=stage)
    ctx.credentials.write_text(f"BOT_ID=bot\nENTITY_ID=entity\nVERSION={version}\nSTAGE={stage}\n")
    ctx.binding.device_provider = provider
    targets = await ctx.runtime.targets(ctx.binding)
    result = await ctx.runtime.change(ctx.binding, targets[0], ctx.command, "authorized-manager")
    assert result["status"] == "changed"
    assert ctx.ignore.read_text() == "workspace/cache\n"
    assert result["entry_count"] == 1
    again = await ctx.runtime.change(ctx.binding, targets[0], ctx.command, "authorized-manager")
    assert again["status"] == "unchanged"
    removed = await ctx.runtime.change(ctx.binding, targets[0], replace(ctx.command, operation="remove"), "authorized-manager")
    assert removed["status"] == "changed" and ctx.ignore.read_bytes() == b""
    assert len({data["request_id"] for data in ctx.captured}) == 3
    assert all("authorization" not in data for data in ctx.captured)
    assert ctx.client.post("/api/bot/publish-ignore", json=ctx.captured[0]).status_code == 409
    assert ctx.ignore.read_bytes() == b""


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [
    "BOT_ID=other\nENTITY_ID=entity\nSTAGE=draft\n",
    "BOT_ID=bot\nENTITY_ID=other\nSTAGE=draft\n",
    "BOT_ID=bot\nENTITY_ID=entity\nSTAGE=online\n",
    "BOT_ID=bot\nENTITY_ID=entity\n",
])
async def test_draft_runtime_identity_mismatch(contract, identity):
    ctx = contract
    ctx.command = replace(ctx.command, stage="draft")
    ctx.credentials.write_text(identity)
    result = await ctx.runtime.change(ctx.binding, "replica-a", ctx.command, "authorized-manager")
    assert result["status"] == "failed"
    assert not ctx.ignore.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_wrong_runtime_identity_is_not_mutated(contract, provider):
    ctx = contract
    ctx.binding.device_provider = provider
    ctx.credentials.write_text("BOT_ID=other\nENTITY_ID=entity\nSTAGE=online\n")
    target = (await ctx.runtime.targets(ctx.binding))[0]
    result = await ctx.runtime.change(ctx.binding, target, ctx.command, "authorized-manager")
    assert result["status"] == "failed"
    assert not ctx.ignore.exists()
    assert ctx.client.post("/api/bot/publish-ignore", json=ctx.captured[0]).status_code == 409


@pytest.mark.asyncio
async def test_invalid_path_cannot_mutate(contract):
    ctx = contract
    await ctx.runtime.change(ctx.binding, "replica-a", ctx.command, "authorized-manager")
    data = dict(ctx.captured[0])
    data["path"] = "../protected"
    assert ctx.client.post("/api/bot/publish-ignore", json=data).status_code == 422
    assert ctx.ignore.read_text() == "workspace/cache\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("stage", ["draft", "verify", "online"])
@pytest.mark.parametrize("contents", [None, b"# comment\r\n./workspace/bin/\r\nworkspace/bin\n"])
async def test_query_across_real_engine_without_writes(contract, provider, stage, contents):
    from hashlib import sha256
    from agentclaw.community.kernel.publish_ignore import PublishIgnoreQuery

    ctx = contract
    ctx.credentials.write_text(f"BOT_ID=bot\nENTITY_ID=entity\nSTAGE={stage}\n")
    ctx.binding.device_provider = provider
    if contents is not None:
        ctx.ignore.write_bytes(contents)
    before = {path.name: path.read_bytes() for path in ctx.ignore.parent.iterdir()}
    result = await ctx.runtime.query(
        ctx.binding, "replica-a", PublishIgnoreQuery("bot", "entity", stage, "query"), "manager",
    )
    assert result["status"] == "success"
    assert result["paths"] == ([] if contents is None else ["workspace/bin", "workspace/bin"])
    assert result["entry_count"] == len(result["paths"])
    assert result["revision"] == sha256(contents or b"").hexdigest()
    assert before == {path.name: path.read_bytes() for path in ctx.ignore.parent.iterdir()}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_publish_symlink_preflight(contract, tmp_path, monkeypatch, provider):
    from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
    from agentclaw.community.adapters.http.service_bot.router_publish import query_publish_symlinks
    from agentclaw.community.core.service_bot.services import publish_ignore_service as module
    from agentclaw.community.core.bot_collaborator.models import PermissionLevel
    from engine.community.plugins import publish_ignore

    home = tmp_path / "home"
    monkeypatch.setattr(publish_ignore, "HOME", home)
    monkeypatch.setattr(module, "get_bot_dir", lambda *args: tmp_path)
    src = tmp_path / "4/openclaw"
    dst = home / ".openclaw"
    (src / "workspace/dir").mkdir(parents=True)
    (src / "workspace/skills/item").mkdir(parents=True)
    (src / "ignored").mkdir()
    (src / "file").touch()
    (src / "link").symlink_to("missing")
    (dst / "workspace/skills").mkdir(parents=True)
    (dst / "workspace/skills/item").symlink_to("missing")
    (dst / "ignored").symlink_to("missing")
    (dst / "unrelated").symlink_to("missing")
    contract.ignore.write_text("ignored\n")
    contract.binding.device_provider = provider
    bot = dict(id=1, owner_id="owner", bot_type="service", bot_id="bot", entity_id="entity")
    publication = NS(ext={"migration_path": "/mount/4/openclaw", "build_target_path": str(src)})
    service = module.PublishIgnoreService(
        Mock(get_by_id_and_entity=Mock(return_value=bot)),
        Mock(resolve=Mock(return_value=NS(binding_id=44))),
        Mock(get_by_id=Mock(return_value=contract.binding)),
        Mock(get_operable_permission_level=Mock(return_value=PermissionLevel.ADMIN)),
        contract.runtime, "test", Mock(get_by_source_bot_and_version=Mock(return_value=publication)),
    )

    async def check():
        return await query_publish_symlinks(
            "bot", "entity", "online", 4, AuthenticatedUser("id", "actor", "name"), service
        )

    response = await check()
    assert response.success and response.data["results"][0]["conflicts"] == []
    service.publishes.get_by_source_bot_and_version.assert_called_once_with(1, 4, "test")
    # Only the managed config file is exempt, not its parents or namesakes.
    (src / "workspace/config").mkdir()
    (src / "workspace/config/mcporter.json").touch()
    (src / "mcporter.json").touch()
    (dst / "workspace/config").mkdir()
    (dst / "workspace/config/mcporter.json").symlink_to("missing")
    (dst / "mcporter.json").symlink_to("missing")
    assert (await check()).data["results"][0]["conflicts"] == ["mcporter.json"]
    assert "workspace/config/mcporter.json" not in contract.captured[-1]["paths"]
    (dst / "mcporter.json").unlink()
    (dst / "workspace/config").rename(dst / "saved-config")
    (dst / "workspace/config").symlink_to("missing")
    assert (await check()).data["results"][0]["conflicts"] == ["workspace/config"]
    (dst / "workspace/config").unlink()
    (dst / "workspace/dir").symlink_to(src)
    (dst / "file").symlink_to("missing")
    response = await check()
    result = response.data["results"][0]
    assert response.success and result["conflicts"] == ["file", "workspace/dir"]
    assert result["target_id"] == ("replica-a" if provider == "baas" else "runtime-binding")
    assert (dst / "workspace/dir").readlink() == src
    assert (dst / "file").is_symlink()
    assert str(tmp_path) not in response.model_dump_json()
    (tmp_path / "4/.local/bin").mkdir(parents=True)
    (tmp_path / "4/.local/bin/run").touch()
    (home / ".local").symlink_to("missing")
    assert (await check()).data["results"][0]["conflicts"] == [".local", "file", "workspace/dir"]
    (tmp_path / "4/claude_code/claude").mkdir(parents=True)
    (tmp_path / "4/claude_code/claude/config").touch()
    (home / ".claude").mkdir()
    (home / ".claude/config").symlink_to("missing")
    publication.ext["build_target_path"] = str(tmp_path / "4/claude_code")
    publication.ext["migration_path"] = "/mount/4/claude_code"
    contract.ignore.write_text(".local/bin\n")
    assert (await check()).data["results"][0]["conflicts"] == ["claude/config"]
    # Skill roots are checked before ignore processing even for absent slices.
    contract.ignore.write_text(".local/bin\nworkspace\nskills\n")
    (home / ".claude/skills").symlink_to("missing")
    (home / ".claude_code/workspace").mkdir(parents=True)
    (home / ".claude_code/workspace/skills-pool").symlink_to("missing")
    assert (await check()).data["results"][0]["conflicts"] == [
        "claude/config", "claude/skills", "workspace/skills-pool"
    ]
    publication.ext["build_target_path"] = str(src)
    publication.ext["migration_path"] = "/mount/4/openclaw"
    contract.ignore.write_text(".local/bin\nworkspace/skills\nignored\n")
    (dst / "workspace/skills").rename(dst / "moved")
    (dst / "workspace/skills").symlink_to("moved")
    assert (await check()).data["results"][0]["conflicts"] == ["file", "workspace/dir", "workspace/skills"]
    contract.credentials.write_text("BOT_ID=wrong\nENTITY_ID=entity\nSTAGE=online\n")
    response = await check()
    assert not response.success and "conflicts" not in response.data["results"][0]
    service.permissions.get_operable_permission_level.return_value = PermissionLevel.NONE
    assert (await check()).error_code == 403
    assert len(contract.captured) == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("location,expected", [
    (None, "artifact_unavailable"),
    ("4/other", "unsupported_engine"),
    ("3/openclaw", "artifact_mismatch"),
    ("4/openclaw", "empty_artifact"),
    ("4/claude_code", "preflight_failed"),
])
async def test_preflight_invalid_artifact_stops_before_transport(tmp_path, monkeypatch, location, expected):
    from unittest.mock import AsyncMock

    from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
    from agentclaw.community.adapters.http.service_bot.router_publish import query_publish_symlinks
    from agentclaw.community.core.service_bot.services import publish_ignore_service as module

    monkeypatch.setattr(module, "get_bot_dir", lambda *args: tmp_path)
    (tmp_path / "4/openclaw").mkdir(parents=True)
    publication = NS(ext={"migration_path": "/mount", "build_target_path": str(tmp_path / location)}) if location else None
    runtime = AsyncMock()
    service = module.PublishIgnoreService(
        Mock(), Mock(), Mock(), Mock(), runtime, "test", Mock(get_by_source_bot_and_version=Mock(return_value=publication))
    )
    bot = dict(id=1, bot_id="bot", entity_id="entity")
    monkeypatch.setattr(service, "_resolve_targets", AsyncMock(return_value=(Mock(), ["target"], bot)))
    response = await query_publish_symlinks(
        "bot", "entity", "online", 4, AuthenticatedUser("id", "actor", "name"), service
    )
    assert not response.success and response.message == expected
    assert str(tmp_path) not in response.model_dump_json()
    runtime.symlinks.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_prebuild_snapshot_changes_without_a_version(contract, tmp_path, monkeypatch, provider):
    from unittest.mock import AsyncMock
    from agentclaw.community.core.service_bot.services import publish_precheck
    from engine.community.plugins.file_count_worker import count
    from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
    from agentclaw.community.core.service_bot.services.publish_ignore_service import PublishIgnoreService
    from agentclaw.community.core.bot_collaborator.models import PermissionLevel
    from agentclaw.community.kernel.build_ignore import BuildIgnoreConfig
    from engine.community.plugins import publish_ignore

    bot = dict(id=1, owner_id="owner", bot_type="service", bot_id="bot", entity_id="entity", active_engine="openclaw")
    contract.binding.device_provider = provider
    shared = (
        Mock(get_by_id_and_entity=Mock(return_value=bot)),
        Mock(resolve=Mock(return_value=NS(binding_id=44))),
        Mock(get_by_id=Mock(return_value=contract.binding)),
        Mock(get_operable_permission_level=Mock(return_value=PermissionLevel.ADMIN)),
    )
    plan = NS(engine_type="openclaw", rsync_excludes=["logs/"])
    registry = Mock()
    registry.resolve.return_value.get_build_plan.return_value = plan
    rules = Mock()
    counter = AsyncMock()
    counter.targets.return_value = ["replica-a"]
    counter.query.return_value = dict(status="success", complete=True, file_count=2, skills_local_file_count=0)
    counts = FileCountService(*shared, counter, "test", rules, registry)
    users = Mock()
    targets = PublishIgnoreService(*shared, contract.runtime, "test", users=users)
    draft, online = tmp_path / "draft", tmp_path / "online"
    for name in ("plugin-skills", "plugin-skills-extra", "workspace/plugin-skills"):
        folder = draft / ".openclaw" / name / "sub"
        folder.mkdir(parents=True)
        (folder / "data").touch()
    for path in ("workspace/empty", "logs"):
        (draft / ".openclaw" / path).mkdir(parents=True)
    (online / ".openclaw/workspace").mkdir(parents=True)
    (online / ".openclaw/workspace/empty").symlink_to("missing")
    (online / ".openclaw/logs").symlink_to("missing")
    (online / ".openclaw/plugin-skills").symlink_to("missing")
    (draft / ".local/bin").mkdir(parents=True)
    (draft / ".local/bin/user-tool").touch()
    (online / ".local/bin").mkdir(parents=True)
    (online / ".local/bin/user-tool").symlink_to("missing")
    original = contract.runtime._post_scan

    async def dispatch(binding, target, query, actor, endpoint, body):
        monkeypatch.setattr(publish_ignore, "HOME", draft if query.stage == "draft" else online)
        contract.credentials.write_text(f"BOT_ID=bot\nENTITY_ID=entity\nVERSION=V3\nSTAGE={query.stage}\n")
        return await original(binding, target, query, actor, endpoint, body)

    monkeypatch.setattr(contract.runtime, "_post_scan", dispatch)
    for revision, enabled, paths, decision in [
        (1, False, (), "STOP"),
        (2, False, ("workspace/empty",), "PASS"),
        (3, True, ("workspace/empty",), "STOP"),
        (4, True, ("workspace/empty", ".local/bin/user-tool", "plugin-skills"), "PASS"),
    ]:
        users.exists.side_effect = lambda **kw: enabled and kw["entity_id"] == "entity" and kw["env"] == "test"
        rules.get.return_value = BuildIgnoreConfig(paths, revision)
        result = await publish_precheck.run("bot", "entity", "actor", "id",
                                            publish_precheck.PublishPrecheckRequest(stage="online"), counts, targets)
        assert result["status"] == result["decision"] == decision
        assert result["items"][0]["result"]["ignore_revision"] == revision
        assert rules.get.call_count == revision
        policy = counter.query.await_args.args[-1]
        assert rules.get.return_value.paths == paths
        assert policy.paths == tuple(dict.fromkeys((*paths, "plugin-skills")))
        assert count(str(draft / ".openclaw"), ".", paths=policy.paths) == 2
        assert contract.captured[-2]["ignored"] == list(policy.paths)
        manifest = contract.captured[-1]["paths"]
        assert not any(p == "plugin-skills" or p.startswith("plugin-skills/") for p in manifest)
        assert {"plugin-skills-extra/sub/data", "workspace/plugin-skills/sub/data"} <= set(manifest)
        assert contract.captured[-2]["include_runtime_artifacts"] is enabled
        assert contract.captured[-1]["cli_paths"] == ([".local/bin/user-tool"] if revision == 3 else [])
        assert result["items"][1]["result"]["conflict_count"] == (1 if decision == "STOP" else 0)


def test_draft_default_does_not_consume_user_rule_quota(contract):
    from pydantic import ValidationError
    from engine.community.core.publish_ignore.models import DraftPathsQuery

    rules = [f"path-{i}" for i in range(50000)]
    params = dict(expected_target=dict(bot_id="bot", entity_id="entity", stage="draft"),
                  request_id="id", engine="openclaw", excludes=[])
    assert DraftPathsQuery(**params, ignored=[*rules, "plugin-skills"]).ignored[:-1] == rules
    with pytest.raises(ValidationError):
        DraftPathsQuery(**params, ignored=[*rules, "extra"])
