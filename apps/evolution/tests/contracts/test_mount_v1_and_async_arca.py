"""Contracts for mount_v1 sandbox runtime, MountSpec allowlist verification, and async ARCA lifecycle."""

from __future__ import annotations

import asyncio
import gzip
import json
import subprocess
import sys
import time
from pathlib import Path
from secrets import token_hex

import httpx
import pytest

from avernet_evolution.core.evolution_strategy import (
    Completion,
    ExitStatus,
    LocalSubagentRunner,
    SubagentResult,
)
from avernet_evolution.plugins.arca_agent import ASYNC_COMMAND, INSTANCES, Arca, MountSpec
from avernet_evolution.plugins.mount_step import execute_mounted

ROOT = Path(__file__).resolve().parents[2]
AICODING_DIR = ROOT / "examples/image-strategies/aicoding-rsi"
IMAGE = "registry.test/plugins/aicoding@sha256:" + "a" * 64
SID = "sandbox-mount-async"
RID = "c" * 32


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _seed_mounted_dirs(tmp_path: Path) -> tuple[Path, Path, Path, Path, str]:
    shared = tmp_path / "shared"
    run_in = tmp_path / "run_in"
    work = tmp_path / "work"
    out = tmp_path / "out"
    for d in (shared, run_in, work, out):
        d.mkdir(parents=True)

    # Create a real git bundle under shared/repos/ocb/<sha>.bundle
    src_repo = tmp_path / "src_ocb"
    src_repo.mkdir()
    _git(src_repo, "init", "-b", "dev")
    _git(src_repo, "config", "user.email", "test@example.invalid")
    _git(src_repo, "config", "user.name", "Test")
    (src_repo / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (src_repo / "docs").mkdir()
    (src_repo / "docs/README.md").write_text("# Docs\n", encoding="utf-8")
    _git(src_repo, "add", ".")
    _git(src_repo, "commit", "-m", "init")
    sha = _git(src_repo, "rev-parse", "HEAD")

    bundle = shared / "repos/ocb" / f"{sha}.bundle"
    bundle.parent.mkdir(parents=True)
    _git(src_repo, "bundle", "create", str(bundle), "HEAD")

    # Seed one archived task under shared/aicoding/tasks/
    tdir = shared / "aicoding/tasks/agentclaw/W1/D900"
    sdir = tdir / "sessions/s1/20261210T000000Z"
    sdir.mkdir(parents=True)
    (tdir / "task.json").write_text(
        json.dumps(
            {
                "app": "agentclaw",
                "space_id": "W1",
                "dima_id": "D900",
                "title": "Mount runtime test",
                "current": {"status": "Closed", "terminal_review_eligible": True},
                "prs": [],
                "sessions": ["s1"],
            }
        ),
        encoding="utf-8",
    )
    (tdir / "dima.json").write_text('{"feedback": "Missing doc note"}\n', encoding="utf-8")
    with gzip.open(sdir / "rollout.jsonl.gz", "wb") as gz:
        gz.write(b'{"event":"done"}\n')
    return shared, run_in, work, out, sha


class _StubModels:
    async def complete(self, *, messages, model=None, max_tokens=4096) -> Completion:
        return Completion(
            text=json.dumps(
                {
                    "selected": {
                        "title": "Add routing note",
                        "rationale": "Document missing routing rule",
                        "repos": ["ocb"],
                        "task_keys": ["agentclaw/W1/D900"],
                        "scope_mode": "repo_scoped",
                        "instructions": "Update docs/routing.md",
                    }
                }
            ),
            model="stub",
            cost_usd=0.01,
        )


def test_mount_v1_executes_aicoding_strategy_and_emits_verified_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared, run_in, work, out, sha = _seed_mounted_dirs(tmp_path)
    monkeypatch.syspath_prepend(str(AICODING_DIR))

    async def handle_subagent(role, prompt, workdir, read_only, max_turns):
        if role == "judge":
            return SubagentResult(
                role="judge", exit_status=ExitStatus.COMPLETED, text="Found missing routing doc"
            )
        if role == "optimizer":
            assert workdir is not None and not read_only
            (workdir / "docs/routing.md").write_text("# Routing\n- Rule 1\n", encoding="utf-8")
            return SubagentResult(
                role="optimizer", exit_status=ExitStatus.COMPLETED, text="Wrote docs/routing.md"
            )
        if role == "reviewer":
            assert read_only
            return SubagentResult(
                role="reviewer",
                exit_status=ExitStatus.COMPLETED,
                text=json.dumps({"approved": True, "notes": "looks good"}),
            )
        raise AssertionError(role)

    job = {
        "io_mode": "mount_v1",
        "profile": "aicoding-rsi@1",
        "stage": "strategy",
        "run_id": "run_mount_01",
        "attempt": 1,
        "ref": "examples/aicoding-rsi@1.0.0",
        "paths": {
            "shared_dir": str(shared),
            "run_input_dir": str(run_in),
            "work_dir": str(work),
            "output_dir": str(out),
        },
        "frozen": {
            "archive_sha": sha,
            "repos": {"ocb": {"sha": sha, "bundle": f"repos/ocb/{sha}.bundle"}},
        },
        "mutation_scope": {
            "repo_allowlist": ["ocb:docs/**"],
            "repo_pins": ["*:.github/**"],
        },
        "params": {"max_themes": 1},
    }

    receipt = asyncio.run(
        execute_mounted(
            job,
            manifest_path=AICODING_DIR / "strategy.json",
            models=_StubModels(),
            subagents=LocalSubagentRunner(handle_subagent),
        )
    )
    assert receipt["io_mode"] == "mount_v1"
    assert receipt["status"] == "ok"
    assert receipt["result_file"] == "result.json"
    assert json.loads((out / "status.json").read_text())["status"] == "completed"

    result = json.loads((out / "result.json").read_text())
    assert result["candidate"]["kind"] == "repo_patch"
    assert result["candidate"]["scope_mode"] == "repo_scoped"
    assert "state/analyses/index.json" in result["files"]
    assert "candidate/repo_patches.json" in result["files"]
    assert "candidate/patches/00_ocb.diff" in result["files"]

    # Invalid params must fail closed and write failed status.json
    bad_out = tmp_path / "bad_out"
    bad_job = job | {"paths": job["paths"] | {"output_dir": str(bad_out)}, "params": {"unknown_key": 1}}
    with pytest.raises(ValueError, match="invalid strategy params"):
        asyncio.run(execute_mounted(bad_job, manifest_path=AICODING_DIR / "strategy.json"))
    assert json.loads((bad_out / "status.json").read_text())["status"] == "failed"


@pytest.mark.parametrize(
    "fault",
    [None, "perm-escalated", "extra-mount", "unexpected-nas", "unapproved-domain", "launch-fail"],
)
def test_arca_async_mount_lifecycle_and_fail_closed_guards(
    fault: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    platform_key = token_hex(32)
    monkeypatch.setattr("avernet_evolution.plugins.arca_agent.time.sleep", lambda _: None)
    calls: list[str] = []
    ownership_holder: list[dict] = []

    mounts = [
        MountSpec(id="shared", remote_dir="/rsi/shared", local_dir="/mnt/rsi-input/shared", permission="ro"),
        MountSpec(id="output", remote_dir="/rsi/runs/r1/out", local_dir="/mnt/rsi-output", permission="rw"),
    ]

    def platform(req: httpx.Request) -> httpx.Response:
        calls.append(req.method)
        if req.url.path == INSTANCES:
            body = json.loads(req.content)
            assert body["ttl_in_minutes"] == 720
            assert body["resource_spec"] == {"cpu": 4, "memory": 8, "disk": 30}
            assert len(body["mount_points"]) == 2
            ownership_holder.append(body["metadata"])
            return httpx.Response(200, json={"success": True, "data": {"sandbox_id": SID}})
        if req.method == "GET":
            status = "DESTROYED" if "DELETE" in calls else "RUNNING"
            returned_mounts = [
                {
                    "remoteDir": "/rsi/shared",
                    "localDir": "/mnt/rsi-input/shared",
                    "permission": "READ_WRITE" if fault == "perm-escalated" else "READ_ONLY",
                },
                {
                    "remoteDir": "/rsi/runs/r1/out",
                    "localDir": "/mnt/rsi-output",
                    "permission": "READ_WRITE",
                },
            ]
            if fault == "extra-mount":
                returned_mounts.append(
                    {"remoteDir": "/other", "localDir": "/mnt/other", "permission": "READ_ONLY"}
                )
            rules = [{"domains": ["evil.example" if fault == "unapproved-domain" else "llm-gw.example"]}]
            data: dict = {
                "sandbox_id": SID,
                "tenantIdentity": "team",
                "status": status,
                "metadata": ownership_holder[0],
                "image": IMAGE,
                "template_id": "tpl-rsi",
                "template_version": 2,
                "mountPoints": returned_mounts,
                "outbound_operation_rule": {"header_operation_rules": rules},
            }
            if fault == "unexpected-nas":
                data["storage"] = {"storage_id": "nas-1"}
            return httpx.Response(200, json={"success": True, "data": data})
        if req.method == "DELETE":
            return httpx.Response(200, json={"success": True, "data": 1})
        body = json.loads(req.content)
        assert body["command"] == ASYNC_COMMAND
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "status": "completed",
                    "exit_code": 1 if fault == "launch-fail" else 0,
                    "outputs": [],
                },
            },
        )

    claim = {
        "run": RID,
        "image": IMAGE,
        "deadline": time.time() + 43200,
        "mounts": mounts,
        "resource_spec": {"cpu": 4, "memory": 8, "disk": 30},
        "allowed_outbound_domains": ["llm-gw.example"],
        "job": {"io_mode": "mount_v1", "stage": "strategy", "run_id": RID},
    }
    with httpx.Client(
        transport=httpx.MockTransport(platform),
        base_url="https://platform.test",
        headers={"x-agent-sandbox-api-key": platform_key},
    ) as client:
        arca = Arca(client, "team", "tpl-rsi", 2)
        if fault is not None:
            with pytest.raises(ValueError):
                arca.start(claim)
            assert calls.count("DELETE") == 1
        else:
            started = arca.start(claim)
            assert started["sandbox"] == SID and started["status"] == "running"
            polled = arca.poll(SID, started["ownership"])
            assert polled == {"sandbox": SID, "status": "RUNNING"}
            cleaned = arca.collect_and_destroy(SID, started["ownership"])
            assert cleaned == {"sandbox": SID, "cleanup": "destroyed"}
            assert calls.count("DELETE") == 1
            assert sys.version_info >= (3, 12)


def test_async_arca_mount_v1_allows_template_pinned_image_without_override() -> None:
    """When claim['image'] is empty, mount_v1 uses the pinned template_version's built-in image."""
    created_bodies: list[dict] = []
    mounts = [
        MountSpec(id="oss-1", remote_dir="/rsi/shared", local_dir="/mnt/rsi/shared", permission="ro"),
        MountSpec(id="oss-1", remote_dir="/rsi/runs/r1/output", local_dir="/mnt/rsi/output", permission="rw"),
    ]
    ownership_holder: dict[str, dict] = {}

    def platform(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == INSTANCES:
            body = json.loads(request.content)
            created_bodies.append(body)
            ownership_holder["meta"] = body["metadata"]
            return httpx.Response(200, json={"success": True, "data": {"sandbox_id": SID}})
        if request.method == "GET" and request.url.path == f"{INSTANCES}/{SID}":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "sandbox_id": SID,
                        "tenantIdentity": "team",
                        "status": "RUNNING",
                        "template_id": "tpl-rsi",
                        "templateVersion": 3,
                        "image": "registry.test/team/dockerfile-custom:20261215_tag",
                        "metadata": ownership_holder["meta"],
                        "mountPoints": [
                            {
                                "ossConfig": {"id": m.id},
                                "remoteDir": m.remote_dir,
                                "localDir": m.local_dir,
                                "permission": "READ_ONLY" if m.permission == "ro" else "READ_WRITE",
                            }
                            for m in mounts
                        ],
                    },
                },
            )
        return httpx.Response(
            200,
            json={"success": True, "data": {"status": "completed", "exit_code": 0, "outputs": []}},
        )

    claim = {
        "run": RID,
        "image": "",
        "deadline": time.time() + 3600,
        "mounts": mounts,
        "allowed_outbound_domains": [],
        "job": {"io_mode": "mount_v1", "stage": "strategy", "run_id": RID},
    }
    with httpx.Client(
        transport=httpx.MockTransport(platform),
        base_url="https://platform.test",
        headers={"x-agent-sandbox-api-key": "k"},
    ) as client:
        arca = Arca(client, "team", "tpl-rsi", 3)
        started = arca.start(claim)
        assert started["sandbox"] == SID
        assert "image" not in created_bodies[0]
        assert created_bodies[0]["template_version"] == 3
