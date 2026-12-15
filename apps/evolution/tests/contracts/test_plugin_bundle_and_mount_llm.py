"""Contracts for Tier 1 mounted plugin bundles, mount_llm CA resolution, and Stage 0 ARCA wire fidelity."""

from __future__ import annotations

import asyncio
import json
import ssl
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
from avernet_evolution.plugins.mount_llm import resolve_llm_ssl_context
from avernet_evolution.plugins.mount_step import execute_mounted
from avernet_evolution.plugins.plugin_bundle import compute_bundle_sha256, stage_plugin_bundle

ROOT = Path(__file__).resolve().parents[2]
AICODING_DIR = ROOT / "examples/image-strategies/aicoding-rsi"
PUBLISH_SCRIPT = ROOT / "scripts/publish_plugin_bundle.py"
IMAGE = "registry.test/plugins/rsi-base@sha256:" + "b" * 64


def test_resolve_llm_ssl_context_honors_env_and_system_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RSI_CA_BUNDLE", raising=False)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)

    # Missing explicit CA path must fail closed.
    monkeypatch.setenv("RSI_CA_BUNDLE", str(tmp_path / "missing.pem"))
    with pytest.raises(ValueError, match="missing CA bundle"):
        resolve_llm_ssl_context()

    # Valid explicit CA file (use certifi's PEM as a real parseable CA bundle).
    import certifi

    monkeypatch.setenv("RSI_CA_BUNDLE", certifi.where())
    ctx = resolve_llm_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)

    # Fallback to SSL_CERT_FILE when RSI_CA_BUNDLE is unset.
    monkeypatch.delenv("RSI_CA_BUNDLE")
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    ctx2 = resolve_llm_ssl_context()
    assert isinstance(ctx2, ssl.SSLContext)

    # Fallback to system CA bundle when both env vars are unset.
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setattr("avernet_evolution.plugins.mount_llm._SYSTEM_CA_BUNDLES", (certifi.where(),))
    ctx3 = resolve_llm_ssl_context()
    assert isinstance(ctx3, ssl.SSLContext)


def test_tier1_mounted_plugin_bundle_verifies_and_rejects_tampering(tmp_path: Path) -> None:
    staged = tmp_path / "mnt_plugin"
    manifest, bundle_sha, file_count = stage_plugin_bundle(AICODING_DIR, staged)
    assert manifest.ref == "examples/aicoding-rsi@1.0.0"
    assert bundle_sha.startswith("sha256:")
    assert file_count >= 2
    assert not (staged / "Dockerfile.arca").exists()
    assert compute_bundle_sha256(staged) == bundle_sha

    # Execute mount_v1 using paths.plugin_dir + plugin_sha256 (no EVOLUTION_STRATEGY_MANIFEST needed).
    shared = tmp_path / "shared"
    run_in = tmp_path / "run_in"
    work = tmp_path / "work"
    out = tmp_path / "out"
    for d in (shared / "aicoding/tasks", run_in, work, out):
        d.mkdir(parents=True)

    class _NoopModels:
        async def complete(self, *, messages, model=None, max_tokens=4096) -> Completion:
            return Completion(text="{}", model="stub", cost_usd=0.0)

    async def _noop_subagent(role, prompt, workdir, read_only, max_turns):
        return SubagentResult(role=role, exit_status=ExitStatus.COMPLETED, text="ok")

    job = {
        "io_mode": "mount_v1",
        "profile": "aicoding-rsi@1",
        "stage": "strategy",
        "run_id": "run_tier1_01",
        "attempt": 1,
        "ref": "examples/aicoding-rsi@1.0.0",
        "paths": {
            "shared_dir": str(shared),
            "run_input_dir": str(run_in),
            "work_dir": str(work),
            "output_dir": str(out),
            "plugin_dir": str(staged),
        },
        "plugin_sha256": bundle_sha,
        "params": {"analysis_only": True},
    }
    receipt = asyncio.run(
        execute_mounted(job, models=_NoopModels(), subagents=LocalSubagentRunner(_noop_subagent))
    )
    assert receipt["status"] == "ok"
    assert json.loads((out / "status.json").read_text())["status"] == "completed"

    # Missing plugin_sha256 with plugin_dir must fail validation.
    bad_no_hash = {k: v for k, v in job.items() if k != "plugin_sha256"}
    with pytest.raises(ValueError, match="plugin_sha256"):
        asyncio.run(execute_mounted(bad_no_hash))

    # Tampering a file inside /mnt/rsi/plugin must fail closed.
    tampered_out = tmp_path / "out_tampered"
    (staged / "extra.py").write_text("print('smuggled')\n", encoding="utf-8")
    tampered_job = job | {"paths": job["paths"] | {"output_dir": str(tampered_out)}}
    with pytest.raises(ValueError, match="sha256 mismatch"):
        asyncio.run(execute_mounted(tampered_job))
    assert json.loads((tampered_out / "status.json").read_text())["status"] == "failed"


def test_publish_plugin_bundle_cli_dry_run() -> None:
    proc = subprocess.run(
        [sys.executable, str(PUBLISH_SCRIPT), "--plugin-dir", str(AICODING_DIR), "--dry-run"],
        check=True,
        capture_output=True,
        text=True,
    )
    receipt = json.loads(proc.stdout)
    assert receipt["ref"] == "examples/aicoding-rsi@1.0.0"
    assert receipt["bundle_sha256"].startswith("sha256:")
    assert receipt["dry_run"] is True
    assert receipt["file_count"] >= 2


def test_arca_start_matches_stage0_real_wire_format_and_cold_start_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify exact Stage 0 ARCA response shape: camelCase mountPoints, platform x-arca-sandbox-id, and 502 retry."""

    monkeypatch.setattr("avernet_evolution.plugins.arca_agent.time.sleep", lambda _: None)
    ownership_holder: list[dict] = []
    exec_attempts = 0
    captured_env: dict[str, str] = {}

    mounts = [
        MountSpec(id="OSS_bucket_id", remote_dir="/rsi/shared", local_dir="/mnt/rsi/shared", permission="ro"),
        MountSpec(
            id="OSS_bucket_id",
            remote_dir="/rsi/runs/r1/output",
            local_dir="/mnt/rsi/output",
            permission="rw",
        ),
    ]

    def platform(req: httpx.Request) -> httpx.Response:
        nonlocal exec_attempts
        if req.url.path == INSTANCES:
            body = json.loads(req.content)
            ownership_holder.append(body["metadata"])
            return httpx.Response(200, json={"success": True, "data": {"sandbox_id": "ARCA-SANDBOX-1"}})
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "sandbox_id": "ARCA-SANDBOX-1",
                        "tenantIdentity": "tenant-a",
                        "status": "RUNNING",
                        "template_id": "ARCA-TEMPLATE-1",
                        "templateVersion": "1",
                        "image": IMAGE,
                        "metadata": ownership_holder[0],
                        "mountPoints": [
                            {
                                "ossConfig": None,
                                "mountPointList": None,
                                "id": "OSS_bucket_id",
                                "remoteDir": "/rsi/shared",
                                "localDir": "/mnt/rsi/shared",
                                "permission": "ro",
                                "type": None,
                                "nasServer": None,
                            },
                            {
                                "ossConfig": None,
                                "mountPointList": None,
                                "id": "OSS_bucket_id",
                                "remoteDir": "/rsi/runs/r1/output",
                                "localDir": "/mnt/rsi/output",
                                "permission": "rw",
                                "type": None,
                                "nasServer": None,
                            },
                        ],
                        "outbound_operation_rule": {
                            "header_operation_rules": [
                                {
                                    "domains": ["*.internal.example", "*.corp.example"],
                                    "action": "set",
                                    "header_name": "x-arca-sandbox-id",
                                    "value": "arca***I=",
                                    "placeholder": "",
                                    "separator": "",
                                },
                                {
                                    "domains": ["llm-gw.example"],
                                    "action": "replace",
                                    "header_name": "x-api-key",
                                    "value": "secret-ref",
                                    "placeholder": "${API-KEY}",
                                    "separator": "",
                                },
                            ]
                        },
                    },
                },
            )
        if req.url.path.endswith("/terminal/exec_command"):
            exec_attempts += 1
            if exec_attempts <= 2:
                return httpx.Response(502, json={"success": False, "code": "11-50201"})
            body = json.loads(req.content)
            assert body["command"] == ASYNC_COMMAND
            captured_env.update(body["env_vars"])
            return httpx.Response(
                200, json={"success": True, "data": {"status": "completed", "exit_code": 0, "outputs": []}}
            )
        raise AssertionError(f"unexpected {req.method} {req.url}")

    claim = {
        "run": "r" * 32,
        "image": IMAGE,
        "deadline": time.time() + 3600,
        "mounts": mounts,
        "allowed_outbound_domains": ["llm-gw.example"],
        "env_vars": {
            "RSI_LLM_ENDPOINT": "https://llm-gw.example/api/anthropic",
            "RSI_LLM_MODEL": "claude-sonnet",
            "RSI_LLM_API_KEY": "${API-KEY}",
        },
        "job": {"io_mode": "mount_v1", "stage": "strategy", "run_id": "r" * 32},
    }
    with httpx.Client(
        transport=httpx.MockTransport(platform),
        base_url="https://platform.test",
        headers={"x-agent-sandbox-api-key": token_hex(16)},
    ) as client:
        arca = Arca(client, "tenant-a", "ARCA-TEMPLATE-1", 1)
        started = arca.start(claim)
        assert started["sandbox"] == "ARCA-SANDBOX-1"
        assert exec_attempts == 3
        assert captured_env["RSI_LLM_ENDPOINT"] == "https://llm-gw.example/api/anthropic"
        assert captured_env["RSI_LLM_API_KEY"] == "${API-KEY}"

        # Disallowed env var must be rejected before creating a sandbox.
        bad_claim = claim | {"env_vars": {"LD_PRELOAD": "/tmp/evil.so"}}
        with pytest.raises(ValueError, match="disallowed mount_v1 env var"):
            arca.start(bad_claim)
