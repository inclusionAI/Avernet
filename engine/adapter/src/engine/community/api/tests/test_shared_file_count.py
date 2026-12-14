"""File count contract through real Engine composition and local subprocess I/O."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.community.api.file.router import router
from engine.community.core.file.protocol import FileService
from engine.community.engines.claude_code.engine import ClaudeCodeCommunityEngine
from engine.community.manager import EngineManager


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CODE_DEFAULT_CWD", raising=False)
    monkeypatch.delenv("RELAY_DEFAULT_CWD", raising=False)
    return home


def client_for(monkeypatch, *, legacy=False):
    engine = ClaudeCodeCommunityEngine()
    if legacy:
        class LegacyFileService(FileService):
            pass
        engine._file = LegacyFileService()
    manager = EngineManager("claude_code")
    manager._active_engine = engine
    monkeypatch.setattr(EngineManager, "_instance", manager)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize("legacy", [False, True])
def test_shared_count_works_without_engine_file_implementation(world, monkeypatch, caplog, legacy):
    root = world / ".claude_code/workspace/config"
    (root / "nested").mkdir(parents=True)
    (root / "one").write_text("one")
    (root / "nested/two").write_text("two")
    with client_for(monkeypatch, legacy=legacy) as client, caplog.at_level("INFO"):
        response = client.get("/api/file/count", params={"path": "workspace/config", "request_id": "count-1"},
                              headers={"Authorization": "Bearer do-not-log-credential"})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["file_count"] == 2
    assert response.json()["data"]["path"] == "workspace/config"
    events = [r for r in caplog.records if r.name == "api-file"]
    assert [r.msg for r in events] == ["engine.file_count.request", "engine.file_count.response"]
    assert all(r.fields["request_id"] == "count-1" for r in events)
    assert events[-1].fields["response"]["file_count"] == 2
    assert "do-not-log-credential" not in str([r.__dict__ for r in caplog.records])
    assert any(r.msg == "engine.file_count.cleanup" for r in caplog.records)


@pytest.mark.parametrize("setting", ["CLAUDE_CODE_DEFAULT_CWD", "RELAY_DEFAULT_CWD"])
def test_custom_workspace_does_not_reinterpret_relative_paths_or_allow_parent(world, monkeypatch, setting):
    workspace = world / "custom/project"
    (workspace / "config").mkdir(parents=True)
    (workspace / "config/one").write_text("one")
    (world / ".claude_code/workspace/config").mkdir(parents=True)
    monkeypatch.setenv(setting, str(workspace))
    with client_for(monkeypatch) as client:
        for path, count in [("workspace/config", 0), (str(workspace / "config"), 1)]:
            response = client.get("/api/file/count", params={"path": path, "request_id": "custom"})
            assert response.status_code == 200, response.text
            assert response.json()["data"]["file_count"] == count
        response = client.get("/api/file/count", params={"path": str(workspace.parent), "request_id": "outside"})
        assert response.status_code == 403
        assert response.json()["detail"] == "path_forbidden"


@pytest.mark.parametrize("path,status,code", [
    ("workspace/missing", 404, "path_not_found"),
    ("workspace/file", 400, "not_directory"),
    ("../outside", 403, "path_forbidden"),
    ("", 400, "invalid_path"),
])
def test_stable_failures_are_logged_without_credentials(world, monkeypatch, caplog, path, status, code):
    root = world / ".claude_code/workspace"
    root.mkdir(parents=True)
    (root / "file").write_text("data")
    with client_for(monkeypatch) as client, caplog.at_level("INFO"):
        response = client.get("/api/file/count", params={"path": path, "request_id": "failure"},
                              headers={"Cookie": "session=do-not-log-cookie"})
    assert response.status_code == status, response.text
    assert response.json()["detail"] == code
    events = [r for r in caplog.records if r.name == "api-file"]
    assert [r.msg for r in events] == ["engine.file_count.request", "engine.file_count.failure"]
    assert events[-1].fields["error_code"] == code
    assert "do-not-log-cookie" not in str([r.__dict__ for r in caplog.records])


def test_links_follow_only_explicit_claude_roots(world, monkeypatch):
    root = world / ".claude_code/workspace"
    root.mkdir(parents=True)
    skills = world / ".claude/skills"
    skills.mkdir(parents=True)
    (skills / "skill.md").write_text("data")
    outside = world / "openclawExt"
    outside.mkdir()
    (outside / "secret").write_text("private")
    (root / "allowed").symlink_to(skills, target_is_directory=True)
    (root / "forbidden").symlink_to(outside, target_is_directory=True)
    (root / "loop").symlink_to(root, target_is_directory=True)
    (root / "dangling").symlink_to(root / "missing")
    with client_for(monkeypatch) as client:
        response = client.get("/api/file/count", params={"path": "workspace", "request_id": "links"})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["file_count"] == 1
        response = client.get("/api/file/count", params={"path": str(outside), "request_id": "outside"})
        assert response.status_code == 403


def test_empty_directory(world, monkeypatch):
    (world / ".claude_code/workspace").mkdir(parents=True)
    with client_for(monkeypatch) as client:
        response = client.get("/api/file/count", params={"path": "workspace", "request_id": "empty"})
    assert response.status_code == 200
    assert response.json()["data"]["file_count"] == 0


@pytest.mark.asyncio
async def test_legacy_protocol_fails_explicitly():
    class LegacyFileService(FileService):
        pass
    with pytest.raises(NotImplementedError):
        await LegacyFileService().count_files("workspace")


@pytest.mark.parametrize("name", ["claude-code", "ClaudeCode", "claude_code"])
def test_alias_uses_canonical_count_layout(world, monkeypatch, name):
    (world / ".claude_code/workspace").mkdir(parents=True)
    with client_for(monkeypatch) as client:
        EngineManager.get_instance()._engine = name
        response = client.get("/api/file/count", params={"path": "workspace", "request_id": "alias"})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["file_count"] == 0


def test_count_tracks_runtime_selection_and_ignores_unrelated_claude_config(world, monkeypatch):
    claw = world / "claw/workspace"
    claw.mkdir(parents=True)
    (claw / "one").write_text("one")
    (world / ".claude_code/workspace").mkdir(parents=True)
    monkeypatch.setenv("OPENCLAW_WORKSPACE_DIR", str(claw))
    with client_for(monkeypatch) as client:
        manager = EngineManager.get_instance()
        for name, count in [("claude_code", 0), ("openclaw", 1), ("claude-code", 0)]:
            manager._engine = name
            response = client.get("/api/file/count", params={"path": "workspace", "request_id": "switch"})
            assert response.status_code == 200, response.text
            assert response.json()["data"]["file_count"] == count
        manager._engine = "openclaw"
        monkeypatch.setenv("CLAUDE_CODE_DEFAULT_CWD", "relative/invalid")
        response = client.get("/api/file/count", params={"path": "workspace", "request_id": "openclaw"})
        assert response.status_code == 200, response.text
        manager._engine = "unknown-runtime"
        response = client.get("/api/file/count", params={"path": "workspace", "request_id": "unknown"})
        assert response.status_code == 501
        assert response.json()["detail"] == "unsupported"


def test_malformed_counter_response_is_a_logged_failure(world, monkeypatch, caplog):
    entered = []

    class InvalidCounter:
        async def count_files(self, path, policy=None, *, timeout_seconds=2.0):
            entered.append(path)
            return None
    monkeypatch.setattr(EngineManager, "file_counter", property(lambda self: InvalidCounter()))
    with client_for(monkeypatch) as client, caplog.at_level("INFO"):
        response = client.get("/api/file/count", params={"path": "workspace", "request_id": "invalid"})
    assert response.status_code == 500
    assert response.json()["detail"] == "scan_failed"
    assert entered == ["workspace"]
    failure = next(record for record in caplog.records if record.msg == "engine.file_count.failure")
    assert failure.fields["request_id"] == "invalid"


def effective_body(**changes):
    return {"path": ".", "request_id": "effective-test", "paths": ["workspace/runs"],
            "ignore_revision": 7, "count_mode": "effective", "exclude_local_skills": False, **changes}


def test_effective_count_uses_layout_and_returns_policy_evidence(world, monkeypatch, caplog):
    root = world / ".claude_code"
    for name in ["workspace/keep/a", "workspace/runs/a", "workspace/skills/skills-local/a",
                 "workspace/skills-pool/skills-local/b", "workspace/skills-pool/skills-repo/shared"]:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("file")
    active = world / ".claude/skills"
    active.mkdir(parents=True)
    (root / "workspace/alias").symlink_to(root / "workspace/skills-pool/skills-local")
    with client_for(monkeypatch) as client, caplog.at_level("INFO"):
        response = client.post("/api/file/count", json=effective_body(), headers={"Authorization": "Bearer never-log-this"})
        raw = client.get("/api/file/count", params={"path": ".", "request_id": "raw"})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["file_count"] == 4
    assert data["skills_local_file_count"] == 3
    assert data["count_mode"] == "effective"
    assert data["ignore_revision"] == 7
    assert data["exclude_local_skills"] is False
    assert data["rule_source"] == "build_ignore"
    assert raw.json()["data"]["file_count"] == 6
    assert raw.json()["data"]["skills_local_file_count"] == 3
    responses = [r for r in caplog.records if r.msg == "engine.file_count.response"]
    assert all(r.fields["response"]["skills_local_file_count"] == 3 for r in responses)
    events = [r for r in caplog.records if r.msg == "engine.file_count.request"]
    assert events[0].fields["paths"] == ["workspace/runs"]
    assert events[0].fields["ignore_revision"] == 7
    scans = [r for r in caplog.records if r.msg == "engine.file_count.scan_completed"]
    assert scans[0].default_skill_filter == "local_only"
    assert scans[0].skipped_non_local_skills == 1
    assert scans[0].skipped_links == {}
    assert scans[1].default_skill_filter == "none"
    assert scans[1].skipped_non_local_skills == 0
    assert "never-log-this" not in str([r.__dict__ for r in caplog.records])


@pytest.mark.parametrize("changes", [
    {"paths": ["../outside"]}, {"paths": ["workspace/*"]}, {"paths": ["/absolute"]},
    {"paths": ["a\x00"]}, {"paths": ["a//b"]}, {"paths": [True]},
    {"ignore_revision": True}, {"ignore_revision": -1}, {"exclude_local_skills": True},
    {"exclude_local_skills": 1}, {"count_mode": "raw"}, {"paths": ["x" * 4097]},
])
def test_effective_count_validates_policy(world, monkeypatch, changes):
    with client_for(monkeypatch) as client:
        response = client.post("/api/file/count", json=effective_body(**changes))
    assert response.status_code == 422, response.text


def test_effective_failure_logs_policy_and_extra_root_unsupported(world, monkeypatch, caplog):
    extra = world / "custom"
    extra.mkdir()
    monkeypatch.setenv("CLAUDE_CODE_DEFAULT_CWD", str(extra))
    with client_for(monkeypatch) as client, caplog.at_level("INFO"):
        response = client.post("/api/file/count", json=effective_body(path=str(extra)))
    assert response.status_code == 501, response.text
    assert response.json()["detail"] == "unsupported"
    events = [r for r in caplog.records if r.msg == "engine.file_count.failure"]
    assert events[-1].fields["ignore_revision"] == 7


def test_effective_large_policy_uses_stdin_and_enforces_rule_limit(world, monkeypatch):
    root = world / ".claude_code/workspace"
    root.mkdir(parents=True)
    (root / "keep").write_text("one")
    paths = [f"workspace/absent-{index}-" + "x" * 200 for index in range(4000)]
    assert sum(len(item.encode()) for item in paths) > 800000
    with client_for(monkeypatch) as client:
        response = client.post("/api/file/count", json=effective_body(paths=paths))
        too_large = client.post("/api/file/count", json=effective_body(paths=paths * 2))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["file_count"] == 1
    assert too_large.status_code == 422


def test_effective_rejects_oversized_or_malformed_transport(world, monkeypatch):
    from engine.community.kernel.file_count import MAX_COUNT_BODY_BYTES

    with client_for(monkeypatch) as client:
        response = client.post("/api/file/count", content=b" " * (MAX_COUNT_BODY_BYTES + 1))
        malformed = client.post("/api/file/count", content=b"{invalid-json")
    assert response.status_code == 413
    assert malformed.status_code == 422


def test_effective_openclaw_custom_root_resolves_local_content(world, monkeypatch):
    from engine.community.engines.openclaw.engine import OpenClawEngine

    workspace = world / "custom/runtime/workspace"
    for name in ["skills/skills-local/old/a", "skills-pool/skills-local/new/b", "keep/c"]:
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("one")
    monkeypatch.setenv("OPENCLAW_WORKSPACE_DIR", str(workspace))
    manager = EngineManager("openclaw")
    manager._active_engine = OpenClawEngine()
    monkeypatch.setattr(EngineManager, "_instance", manager)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post("/api/file/count", json=effective_body(paths=[]))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["file_count"] == 3
    assert response.json()["data"]["skills_local_file_count"] == 2


@pytest.mark.parametrize("timeout", ["0", "-1", "121", "nan", "inf", "true"])
def test_raw_count_rejects_invalid_timeout(world, monkeypatch, timeout):
    with client_for(monkeypatch) as client:
        response = client.get("/api/file/count", params={"path": ".", "request_id": "bad-budget", "timeout_seconds": timeout})
    assert response.status_code == 422


@pytest.mark.parametrize("timeout", [0, -1, 121, True])
def test_effective_count_rejects_invalid_timeout(world, monkeypatch, timeout):
    with client_for(monkeypatch) as client:
        response = client.post("/api/file/count", json=effective_body(timeout_seconds=timeout))
    assert response.status_code == 422


@pytest.mark.parametrize("effective", [False, True])
def test_http_timeout_returns_partial_with_correlated_budget_logs(world, monkeypatch, caplog, effective):
    import asyncio
    import sys
    from engine.community.plugins import file_count as scanner

    original = asyncio.create_subprocess_exec
    processes = []

    async def spawn(*args, **kwargs):
        fd = kwargs["pass_fds"][0]
        script = (f"import mmap,time,runpy; p=runpy.run_path({scanner._WORKER!r})['Progress'](mmap.mmap({fd},49)); "
                  "p.advance();p.advance();time.sleep(60)")
        process = await original(sys.executable, "-c", script, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    with client_for(monkeypatch) as client, caplog.at_level("INFO"):
        if effective:
            response = client.post("/api/file/count", json=effective_body(timeout_seconds=0.25))
        else:
            response = client.get("/api/file/count", params={"path": ".", "request_id": "effective-test", "timeout_seconds": 0.25})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["file_count"] == 2
    assert data["complete"] is False and data["timed_out"] is True
    assert data["timeout_seconds"] == 0.25
    assert all(p.returncode is not None for p in processes)
    events = [r for r in caplog.records if r.name == "api-file"]
    assert events[0].fields["timeout_seconds"] == 0.25
    assert events[-1].fields["response"]["timed_out"] is True
    assert events[-1].fields["request_id"] == "effective-test"


def test_effective_rule_normalization_remains_root_relative(world, monkeypatch, caplog):
    root = world / ".claude_code/workspace"
    (root / "runs").mkdir(parents=True)
    (root / "runs/excluded").write_text("skip")
    (root / "kept").write_text("keep")
    with client_for(monkeypatch) as client, caplog.at_level("INFO"):
        response = client.post("/api/file/count", json=effective_body(paths=["./workspace/runs/"]))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["file_count"] == 1
    request = next(record for record in caplog.records if record.msg == "engine.file_count.request")
    assert request.fields["paths"] == ["workspace/runs"]


def test_effective_domain_policy_errors_do_not_echo_input(world, monkeypatch):
    private_path = "../private-input-not-for-errors"
    with client_for(monkeypatch) as client:
        response = client.post("/api/file/count", json=effective_body(paths=[private_path]))
    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_count_policy"
    assert private_path not in response.text
