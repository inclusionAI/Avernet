"""Backend transport contract against the real Engine file port and filesystem."""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def file_count_contract(tmp_path, monkeypatch):
    repository = Path(__file__).resolve().parents[6]
    monkeypatch.syspath_prepend(str(repository / "engine/adapter/src"))
    from engine.community.api.file import router as file_router
    from engine.community.core.adapters.openclaw.file import OpenClawFileAdapter
    from engine.community.plugins.openclaw.plugin_impl import OpenClawPluginImpl
    from engine.community.plugins.skills_pool.center_content import MountedCenterContentAdapter

    from agentclaw.community.kernel.file_count import FileCountBinding
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterHTTPStatusError
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime

    root = tmp_path.resolve() / "openclaw"
    directory = root / "workspace" / "test_ignore"
    directory.mkdir(parents=True)
    (directory / "nested").mkdir()
    (directory / "one.txt").write_text("one")
    (directory / ".hidden").write_text("hidden")
    (directory / "nested" / "archive.zip").write_bytes(b"not unpacked")
    (directory / "link").symlink_to(directory / "one.txt")
    (directory / "loop").symlink_to(directory, target_is_directory=True)
    (root / ".service_bot_publish_ignore").write_text("workspace/test_ignore\n")
    monkeypatch.setenv("OPENCLAW_WORKSPACE_DIR", str(root / "workspace"))

    file_adapter = OpenClawFileAdapter(
        OpenClawPluginImpl(center_content_adapter=MountedCenterContentAdapter()),
    )
    file_router_module = import_module("engine.community.api.file.router")
    # This contract owns router -> adapter -> real filesystem behavior. Keep it
    # independent of the process-wide EngineManager used by other test files.
    monkeypatch.setattr(file_router_module, "check_capability", lambda _capability: None)
    monkeypatch.setattr(file_router_module, "_file_plugin", lambda: file_adapter)
    app = FastAPI()
    app.include_router(file_router)
    captured = []

    with TestClient(app) as client:
        class DeviceTransport:
            async def invoke(self, conn, method, endpoint, *, params=None, body=None, timeout=None):
                assert conn["device_uuid"] == "replica-a"
                assert endpoint == "/api/file/count"
                assert timeout == 150
                if method == "POST":
                    captured.append(("POST", body))
                    response = client.post(endpoint, json=body)
                else:
                    assert method == "GET"
                    captured.append(("GET", params))
                    response = client.get(endpoint, params=params)
                if response.is_error:
                    raise DeviceAdapterHTTPStatusError(response.status_code, response.text)
                return response.json()

        class ArcaHttp:
            def get(self, url, *, params, headers, timeout):
                assert url == "https://device.example/api/file/count"
                assert timeout == 150
                captured.append(("GET", params))
                return client.get("/api/file/count", params=params)

            def post(self, url, *, json, headers, timeout):
                assert url == "https://device.example/api/file/count"
                assert timeout == 150
                captured.append(("POST", json))
                return client.post("/api/file/count", json=json)

        resolver = Mock(resolve_for_binding_invoke=Mock(return_value=NS(conn_info={
            "url": "https://device.example", "headers": {}, "device_uuid": "replica-a",
        })))
        runtime = HttpFileCountRuntime(
            Mock(list_devices_by_bot_uuid=Mock(return_value=[{"uuid": "replica-a"}])),
            resolver, DeviceTransport(), ArcaHttp(),
        )
        yield NS(runtime=runtime, root=root, directory=directory, captured=captured,
                 binding=lambda provider: FileCountBinding(44, provider, "runtime-device"))


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("stage", ["draft", "verify", "online"])
@pytest.mark.parametrize("absolute", [False, True])
async def test_real_filesystem_count_across_provider_and_stage(file_count_contract, provider, stage, absolute):
    from agentclaw.community.kernel.file_count import FileCountQuery

    ctx = file_count_contract
    path = str(ctx.directory) if absolute else "workspace/test_ignore"
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", stage, path, "contract-request"), "manager",
    )
    assert result["status"] == "success", result
    assert result["file_count"] == 4
    assert result["path"] == path
    assert result["elapsed_ms"] >= 0
    assert ctx.captured[0][0] == "GET"
    assert ctx.captured[0][1]["path"] == path
    assert ctx.captured[0][1]["request_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("path,code", [
    ("workspace/missing", "path_not_found"),
    ("workspace/test_ignore/one.txt", "not_directory"),
    ("../outside", "path_forbidden"),
])
async def test_engine_failure_is_not_zero(file_count_contract, provider, path, code):
    from agentclaw.community.kernel.file_count import FileCountQuery

    ctx = file_count_contract
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", path, "contract-error"), "manager",
    )
    assert result["status"] == "failed"
    assert result["file_count"] is None
    assert result["error_code"] == code


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_external_workspace_link_and_abnormal_links_are_counted_safely(file_count_contract, provider):
    from agentclaw.community.kernel.file_count import FileCountQuery

    ctx = file_count_contract
    extension = ctx.root.parent / "openclawExt" / "clawmind"
    extension.mkdir(parents=True)
    (extension / "one").write_text("one")
    (extension / "two").write_text("two")
    (extension / "file-alias").symlink_to("one")
    (extension / "dangling").symlink_to("missing")
    (extension / "cycle").symlink_to(".", target_is_directory=True)
    (extension / "outside").symlink_to(ctx.root.parent, target_is_directory=True)
    (ctx.root / "workspace" / "clawmind").symlink_to(extension, target_is_directory=True)
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace/clawmind", "contract-links"), "manager",
    )
    assert result["status"] == "success"
    assert result["file_count"] == 3
    assert "error_code" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("kind", ["dangling", "cycle", "outside"])
async def test_abnormal_requested_link_returns_success_zero(file_count_contract, provider, kind):
    from agentclaw.community.kernel.file_count import FileCountQuery

    ctx = file_count_contract
    link = ctx.root / "workspace" / "abnormal"
    target = {"dangling": "missing", "cycle": "abnormal", "outside": str(ctx.root.parent)}[kind]
    link.symlink_to(target, target_is_directory=True)
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace/abnormal", "contract-skip"), "manager",
    )
    assert result["status"] == "success"
    assert result["file_count"] == 0
    assert "error_code" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_filtered_effective_count_real_filesystem_openclaw(file_count_contract, provider):
    from agentclaw.community.kernel.file_count import FileCountFilterSpec, FileCountQuery

    ctx = file_count_contract
    work = ctx.root / "workspace"
    (work / ".git").mkdir(parents=True)
    (work / ".git" / "config").write_text("git")
    (work / "skills-pool" / "skills-local" / "s1").mkdir(parents=True)
    (work / "skills-pool" / "skills-local" / "s1" / "SKILL.md").write_text("local")
    (work / "skills-pool" / "skills-repo" / "r1").mkdir(parents=True)
    (work / "skills-pool" / "skills-repo" / "r1" / "SKILL.md").write_text("repo")
    (work / "skills").mkdir(parents=True)
    (work / "skills" / "skills-local").symlink_to("../skills-pool/skills-local", target_is_directory=True)
    (work / "skills" / "s1").symlink_to("../skills-pool/skills-local/s1", target_is_directory=True)
    (work / "skills" / "r1").symlink_to("../skills-pool/skills-repo/r1", target_is_directory=True)

    # Full count on workspace: test_ignore(4) + .git/config(1) + pool/skills-local(1) + skills/skills-local(1)
    # + skills/s1(1) + pool/skills-repo(1) + skills/r1(1) = 10.
    unfiltered = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace", "req-raw"), "manager",
    )
    assert unfiltered["status"] == "success"
    assert unfiltered["file_count"] == 10

    # Apply build-ignore=["workspace/test_ignore"] + exclude_skills_local=True:
    # Keeps .git/config(1) + pool/skills-repo(1) + skills/r1(1) = 3 (no built-in rsync excludes!).
    spec_both = FileCountFilterSpec(
        apply_build_ignore=True, exclude_skills_local=True,
        ignore_paths=("workspace/test_ignore",), ignore_revision=1, ignore_engine_type="openclaw",
    )
    filtered = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace", "req-both",
                       apply_build_ignore=True, exclude_skills_local=True),
        "manager", filter_spec=spec_both,
    )
    assert filtered["status"] == "success"
    assert filtered["file_count"] == 3
    assert ctx.captured[-1][0] == "POST"

    # Query excluded target directory directly -> success with file_count=0; missing -> path_not_found.
    excluded_dir = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace/test_ignore", "req-excl-dir",
                       apply_build_ignore=True, exclude_skills_local=True),
        "manager", filter_spec=spec_both,
    )
    assert excluded_dir["status"] == "success"
    assert excluded_dir["file_count"] == 0

    missing_dir = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace/test_ignore/missing", "req-missing",
                       apply_build_ignore=True, exclude_skills_local=True),
        "manager", filter_spec=spec_both,
    )
    assert missing_dir["status"] == "failed"
    assert missing_dir["file_count"] is None
    assert missing_dir["error_code"] == "path_not_found"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_filtered_claude_code_extra_root_contract(tmp_path, monkeypatch, provider):
    repository = Path(__file__).resolve().parents[6]
    monkeypatch.syspath_prepend(str(repository / "engine/adapter/src"))
    from engine.community.api.file import router as file_router
    from engine.community.engines.claude_code.engine import ClaudeCodeCommunityEngine
    from engine.community.manager import EngineManager
    from agentclaw.community.kernel.file_count import (
        FileCountBinding,
        FileCountFilterSpec,
        FileCountQuery,
    )
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterHTTPStatusError
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime

    home = tmp_path.resolve() / "home"
    (home / ".claude_code" / "workspace" / "skills-pool" / "skills-local" / "local_s").mkdir(parents=True)
    (home / ".claude_code" / "workspace" / "skills-pool" / "skills-local" / "local_s" / "SKILL.md").write_text("l")
    claude_skills = home / ".claude" / "skills"
    (claude_skills / "s1").mkdir(parents=True)
    (claude_skills / "s2").mkdir(parents=True)
    (claude_skills / "s1" / "SKILL.md").write_text("s1")
    (claude_skills / "s2" / "SKILL.md").write_text("s2")
    (claude_skills / "local_s").symlink_to(
        "../../.claude_code/workspace/skills-pool/skills-local/local_s", target_is_directory=True,
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CODE_DEFAULT_CWD", raising=False)
    monkeypatch.delenv("RELAY_DEFAULT_CWD", raising=False)

    manager = EngineManager("claude_code")
    manager._active_engine = ClaudeCodeCommunityEngine()
    monkeypatch.setattr(EngineManager, "_instance", manager)

    app = FastAPI()
    app.include_router(file_router)
    with TestClient(app) as client:
        class DeviceTransport:
            async def invoke(self, conn, method, endpoint, *, params=None, body=None, timeout=None):
                response = client.post(endpoint, json=body) if method == "POST" else client.get(endpoint, params=params)
                if response.is_error:
                    raise DeviceAdapterHTTPStatusError(response.status_code, response.text)
                return response.json()

        class ArcaHttp:
            def post(self, url, *, json, headers, timeout):
                return client.post("/api/file/count", json=json)

        resolver = Mock(resolve_for_binding_invoke=Mock(return_value=NS(conn_info={
            "url": "https://device.example", "headers": {}, "device_uuid": "replica-cc",
        })))
        runtime = HttpFileCountRuntime(Mock(), resolver, DeviceTransport(), ArcaHttp())
        spec = FileCountFilterSpec(
            apply_build_ignore=True, exclude_skills_local=True,
            ignore_paths=("claude/skills/s1",), ignore_revision=1, ignore_engine_type="claude_code",
        )
        result = await runtime.query(
            FileCountBinding(55, provider, "cc-device"), "replica-cc",
            FileCountQuery("bot", "entity", "draft", str(claude_skills), "req-cc",
                           apply_build_ignore=True, exclude_skills_local=True),
            "manager", filter_spec=spec,
        )
        assert result["status"] == "success", result
        assert result["file_count"] == 1
