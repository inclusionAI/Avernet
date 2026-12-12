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
            async def invoke(self, conn, method, endpoint, *, timeout, params=None, body=None):
                assert conn["device_uuid"] == "replica-a"
                assert method in {"GET", "POST"} and endpoint == "/api/file/count"
                assert timeout == (params if method == "GET" else body)["timeout_seconds"] + 2
                captured.append(params if method == "GET" else body)
                response = client.get(endpoint, params=params) if method == "GET" else client.post(endpoint, json=body)
                if response.is_error:
                    raise DeviceAdapterHTTPStatusError(response.status_code, response.text)
                return response.json()

        class ArcaHttp:
            def get(self, url, *, params, headers, timeout):
                assert url == "https://device.example/api/file/count"
                assert timeout == params["timeout_seconds"] + 2
                captured.append(params)
                return client.get("/api/file/count", params=params)

            def post(self, url, *, json, headers, timeout):
                assert url == "https://device.example/api/file/count"
                assert timeout == json["timeout_seconds"] + 2
                captured.append(json)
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
    # Full-result contracts allow startup time; the partial-worker test owns deadline behavior.
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", stage, path, "contract-request", timeout_seconds=10.0), "manager",
    )
    assert result["status"] == "success", result
    assert result["file_count"] == 4
    assert result["skills_local_file_count"] == 0
    assert result["path"] == path
    assert result["elapsed_ms"] >= 0
    assert result["timeout_seconds"] == 10.0
    assert result["complete"] is True
    assert result["timed_out"] is False
    assert ctx.captured[0]["path"] == path
    assert ctx.captured[0]["request_id"]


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
        FileCountQuery("bot", "entity", "draft", path, "contract-error", timeout_seconds=10.0), "manager",
    )
    assert result["status"] == "failed"
    assert result["file_count"] is None
    assert result["skills_local_file_count"] is None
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
        FileCountQuery("bot", "entity", "draft", "workspace/clawmind", "contract-links", timeout_seconds=10.0), "manager",
    )
    assert result["status"] == "success"
    assert result["file_count"] == 3
    assert result["skills_local_file_count"] == 0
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
        FileCountQuery("bot", "entity", "draft", "workspace/abnormal", "contract-skip", timeout_seconds=10.0), "manager",
    )
    assert result["status"] == "success"
    assert result["file_count"] == 0
    assert result["skills_local_file_count"] == 0
    assert "error_code" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("mode,ignore_local", [("raw", False), ("effective", False), ("effective", True)])
async def test_effective_backend_to_real_engine_worker(file_count_contract, provider, mode, ignore_local, monkeypatch):
    from agentclaw.community.kernel.file_count import FileCountPolicy, FileCountQuery
    from engine.community.config import load_file_count_roots, load_file_count_local_skill_roots
    from engine.community.manager import EngineManager
    from engine.community.plugins.local_file_count import LocalFileCountService

    ctx = file_count_contract
    root, allowed = load_file_count_roots("openclaw")
    counter = LocalFileCountService(root, allowed, load_file_count_local_skill_roots("openclaw"))
    monkeypatch.setattr(EngineManager, "file_counter", property(lambda self: counter))
    local = ctx.root / "workspace/skills-pool/skills-local/my-skill"
    local.mkdir(parents=True)
    (local / "SKILL.md").write_text("local content")
    (ctx.directory / "local-alias").symlink_to(local, target_is_directory=True)
    paths = ("workspace/test_ignore/nested",)
    if ignore_local:
        paths += ("workspace/test_ignore/local-alias",)
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", "workspace/test_ignore", "effective-worker", mode, timeout_seconds=10.0),
        "manager", FileCountPolicy(paths, 7) if mode == "effective" else None,
    )
    assert result["status"] == "success", result
    assert result["file_count"] == (5 if mode == "raw" else (3 if ignore_local else 4))
    assert result["skills_local_file_count"] == (0 if ignore_local else 1)
    if mode == "effective":
        assert result["count_mode"] == "effective"
        assert result["ignore_revision"] == 7
        assert result["exclude_local_skills"] is False
        assert ctx.captured[0]["paths"] == list(paths)
    assert result["complete"] is True
    assert result["timed_out"] is False
    assert result["timeout_seconds"] == 10.0


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("mode,partial_count,local_count", [("raw", 0, 0), ("raw", 3, 2), ("effective", 3, 2)])
async def test_backend_to_real_engine_partial_worker(file_count_contract, provider, mode, partial_count, local_count, monkeypatch):
    import sys
    from agentclaw.community.kernel.file_count import FileCountPolicy, FileCountQuery
    from engine.community.config import load_file_count_roots, load_file_count_local_skill_roots
    from engine.community.manager import EngineManager
    from engine.community.plugins.local_file_count import LocalFileCountService
    from engine.community.plugins import file_count

    ctx = file_count_contract
    root, allowed = load_file_count_roots("openclaw")
    counter = LocalFileCountService(root, allowed, load_file_count_local_skill_roots("openclaw"))
    monkeypatch.setattr(EngineManager, "file_counter", property(lambda self: counter))
    original_spawn = file_count.asyncio.create_subprocess_exec
    processes = []

    async def slow_spawn(*args, **kwargs):
        descriptor = kwargs["pass_fds"][0]
        script = ("import mmap,time,runpy; "
                  f"worker=runpy.run_path({str(Path(file_count.__file__).with_name('file_count_worker.py'))!r}); "
                  f"p=worker['Progress'](mmap.mmap({descriptor},worker['PROGRESS_SIZE'])); "
                  f"[p.advance(i < {local_count}) for i in range({partial_count})]; time.sleep(60)")
        process = await original_spawn(sys.executable, "-c", script, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(file_count.asyncio, "create_subprocess_exec", slow_spawn)
    result = await ctx.runtime.query(
        ctx.binding(provider), "replica-a",
        FileCountQuery("bot", "entity", "draft", ".", "partial-worker", mode, timeout_seconds=1.0),
        "manager", FileCountPolicy((), 7) if mode == "effective" else None,
    )
    assert result["status"] == "success", result
    assert result["file_count"] == partial_count
    assert result["skills_local_file_count"] == local_count
    assert result["timeout_seconds"] == 1.0
    assert result["complete"] is False
    assert result["timed_out"] is True
    assert processes and all(process.returncode is not None for process in processes)
