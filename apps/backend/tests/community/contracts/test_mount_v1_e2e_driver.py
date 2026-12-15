"""End-to-end mocked tests for MountRunDriver (ARCA + OSS + Poolab eval queue + restart resume)."""

from __future__ import annotations

import asyncio
import gzip
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest
from avernet_evolution.core.evolution_strategy import (
    Completion,
    ExitStatus,
    LocalSubagentRunner,
    SubagentResult,
)
from avernet_evolution.core.evolution_verify.rsi_gate import (
    BenchmarkMode,
    GateVerdict,
    PromotionAction,
    PromotionCeiling,
)
from avernet_evolution.plugins.mount_step import execute_mounted
from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.base import Base
from agentclaw.community.core.evolution_runs.baseline_orm import EvolutionBaselineModel
from agentclaw.community.core.evolution_runs.baseline_protocol import BaselineRecord
from agentclaw.community.core.evolution_runs.mount_driver import (
    MountRunDriver,
    MountRunSpec,
    MountRunState,
)
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    MountRunCoordinator,
)
from agentclaw.community.core.evolution_runs.task_index_orm import (
    EvolutionTaskIndexModel,
)
from agentclaw.community.core.repository.implementations.evolution_baseline import (
    SqlEvolutionBaselineRepository,
)
from agentclaw.community.core.repository.implementations.evolution_task_index import (
    SqlEvolutionTaskIndexRepository,
)

_AICODING_STRATEGY_DIR = (
    Path(__file__).resolve().parents[4]
    / "evolution/examples/image-strategies/aicoding-rsi"
)
_COND = "9" * 64


class _LocalDirObjectStore:
    """In-memory/local-directory mock implementing ObjectStoreBridgeProtocol."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def read_bytes(self, rel_path: str) -> bytes | None:
        target = self.root / rel_path.lstrip("/")
        return target.read_bytes() if target.is_file() else None

    def write_bytes(self, rel_path: str, data: bytes) -> None:
        target = self.root / rel_path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def download_prefix(self, remote_prefix: str, local_dir: Path) -> list[str]:
        src = self.root / remote_prefix.lstrip("/")
        copied: list[str] = []
        if not src.is_dir():
            return copied
        for path in sorted(src.rglob("*")):
            if path.is_file():
                rel = path.relative_to(src)
                dest = local_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(path.read_bytes())
                copied.append(rel.as_posix())
        return copied

    def upload_dir(self, local_dir: Path, remote_prefix: str) -> list[str]:
        dst = self.root / remote_prefix.lstrip("/")
        uploaded: list[str] = []
        for path in sorted(local_dir.rglob("*")):
            if path.is_file():
                rel = path.relative_to(local_dir)
                dest = dst / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(path.read_bytes())
                uploaded.append(rel.as_posix())
        return uploaded


class _FakeAsyncSandbox:
    """Mock ARCA async runner verifying mount allowlist, lifecycle, and destruction."""

    def __init__(self) -> None:
        self.started_claims: list[dict] = []
        self.destroyed: list[str] = []
        self.status = "RUNNING"

    def start(self, claim: dict) -> dict:
        self.started_claims.append(claim)
        return {
            "sandbox": "ARCA-SANDBOX-MOCK-1",
            "ownership": {"rsi_run": claim["run"], "rsi_stage": "strategy"},
            "status": "running",
        }

    def poll(self, sid: str, ownership: dict[str, str]) -> dict:
        return {"sandbox": sid, "status": self.status}

    def collect_and_destroy(self, sid: str, ownership: dict[str, str]) -> dict:
        self.destroyed.append(sid)
        self.status = "DESTROYED"
        return {"sandbox": sid, "cleanup": "destroyed"}


def _make_coordinator() -> tuple[MountRunCoordinator, SqlEvolutionBaselineRepository]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[EvolutionTaskIndexModel.__table__, EvolutionBaselineModel.__table__],
    )
    factory = sessionmaker(bind=engine)

    class _FakeDb:
        @contextmanager
        def orm_session(self):
            s = factory()
            try:
                yield s
            finally:
                s.close()

        @contextmanager
        def transactional_orm_session(self):
            s = factory()
            try:
                yield s
                s.commit()
            finally:
                s.close()

    db = _FakeDb()
    base_repo = SqlEvolutionBaselineRepository(db)  # type: ignore[arg-type]
    coord = MountRunCoordinator(SqlEvolutionTaskIndexRepository(db), base_repo)  # type: ignore[arg-type]
    return coord, base_repo


def _seed_shared_store(store: _LocalDirObjectStore, tmp_path: Path) -> str:
    src = tmp_path / "src_ocb"
    src.mkdir()
    subprocess.run(
        ["git", "-C", str(src), "init", "-b", "dev"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(src), "config", "user.email", "t@e.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(src), "config", "user.name", "T"], check=True)
    (src / "docs").mkdir()
    (src / "docs/README.md").write_text("# Docs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(src), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(src), "commit", "-m", "init"], check=True, capture_output=True
    )
    sha = subprocess.run(
        ["git", "-C", str(src), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    bundle_path = store.root / f"rsi/shared/repos/ocb/{sha}.bundle"
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(src), "bundle", "create", str(bundle_path), "HEAD"],
        check=True,
        capture_output=True,
    )
    store.write_bytes(
        "rsi/shared/repos/latest.json",
        json.dumps({"ocb": {"sha": sha, "bundle": f"ocb/{sha}.bundle"}}).encode(),
    )

    tdir = store.root / "rsi/shared/aicoding/tasks/agentclaw/W1/D888"
    sdir = tdir / "sessions/s1/20261214T000000Z"
    sdir.mkdir(parents=True)
    (tdir / "task.json").write_text(
        json.dumps(
            {
                "app": "agentclaw",
                "space_id": "W1",
                "dima_id": "D888",
                "title": "Mount driver E2E",
                "current": {"status": "Closed", "terminal_review_eligible": True},
                "prs": [],
                "sessions": ["s1"],
            }
        )
    )
    (tdir / "dima.json").write_text('{"feedback": "Add mount driver doc"}\n')
    with gzip.open(sdir / "rollout.jsonl.gz", "wb") as gz:
        gz.write(b"{}\n")
    return sha


def test_mount_driver_end_to_end_tier1_restart_resume_and_poolab_queue(
    tmp_path: Path,
) -> None:
    store = _LocalDirObjectStore(tmp_path / "oss")
    sha = _seed_shared_store(store, tmp_path)
    coord, base_repo = _make_coordinator()
    sandbox = _FakeAsyncSandbox()
    driver = MountRunDriver(coordinator=coord, store=store, sandbox=sandbox)

    # Seed an active baseline so after_only is selected.
    base_repo.record_baseline(
        BaselineRecord(
            baseline_id="rsi-baseline-init",
            scope="scope-e2e",
            status="active",
            source_run_id="run_init",
            conditions_sha256=_COND,
            target_revision=sha,
            target_meta={"repos": {"ocb": sha}},
            bundle_sha256=None,
            knowledge_overlay_sha256=None,
            scheduled=10,
            scored=10,
            resolved=7,
            unknown=0,
            baseline_artifact_uri="rsi/runs/run_init/eval/baseline.json",
        )
    )

    # Stage Tier 1 plugin bundle into OSS.
    plugin_dir = store.root / "rsi/plugins/strategy/examples/aicoding-rsi/1.0.0/bundle"
    _, plugin_sha, _ = stage_plugin_bundle(_AICODING_STRATEGY_DIR, plugin_dir)

    spec = MountRunSpec(
        scope="scope-e2e",
        run_id="run_e2e_01",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        plugin_remote_dir="/rsi/plugins/strategy/examples/aicoding-rsi/1.0.0/bundle",
        plugin_sha256=plugin_sha,
        repo_allowlist=("ocb:docs/**",),
        repo_pins=("*:.github/**",),
        params={"max_themes": 1},
        requested_mode=BenchmarkMode.AFTER_ONLY,
        conditions_sha256=_COND,
        ceiling=PromotionCeiling.NONE,
        allowed_outbound_domains=("llm-gw.example",),
    )

    # 1. Start strategy & verify Tier 1 RO plugin mount in ARCA claim.
    state = driver.start_strategy(spec, now=1000.0)
    assert state.phase == "strategy_running"
    claim = sandbox.started_claims[0]
    assert any(
        m["local_dir"] == "/mnt/rsi/plugin" and m["permission"] == "ro"
        for m in claim["mounts"]
    )
    assert claim["job"]["plugin_sha256"] == plugin_sha

    # Simulate host restart by round-tripping MountRunState through JSON.
    state = MountRunState.from_dict(json.loads(json.dumps(state.to_dict())))

    # 2. Poll while still running -> no settlement yet, sandbox stays alive.
    still_running, strat_none = driver.poll_strategy(state, spec, now=1010.0)
    assert still_running.phase == "strategy_running" and strat_none is None
    assert not sandbox.destroyed

    # 3. Run the actual Tier 1 strategy into OSS output dir (simulating sandbox execution).
    class _StubModels:
        async def complete(
            self, *, messages, model=None, max_tokens=4096
        ) -> Completion:
            return Completion(
                text=json.dumps(
                    {
                        "selected": {
                            "title": "Add mount doc",
                            "rationale": "Improve docs",
                            "repos": ["ocb"],
                            "task_keys": ["agentclaw/W1/D888"],
                            "scope_mode": "repo_scoped",
                            "instructions": "Write docs/mount.md",
                        }
                    }
                ),
                model="stub",
                cost_usd=0.01,
            )

    async def _subagent(role, prompt, workdir, read_only, max_turns):
        if role == "judge":
            return SubagentResult(
                role="judge", exit_status=ExitStatus.COMPLETED, text="doc gap"
            )
        if role == "optimizer":
            assert workdir is not None and not read_only
            (workdir / "docs/mount.md").write_text("# Mount\n", encoding="utf-8")
            return SubagentResult(
                role="optimizer", exit_status=ExitStatus.COMPLETED, text="done"
            )
        return SubagentResult(
            role="reviewer",
            exit_status=ExitStatus.COMPLETED,
            text=json.dumps({"approved": True, "notes": "ok"}),
        )

    local_job = dict(claim["job"]) | {
        "paths": {
            "shared_dir": str(store.root / "rsi/shared"),
            "run_input_dir": str(store.root / "rsi/runs/run_e2e_01/input"),
            "work_dir": str(tmp_path / "sb_work"),
            "output_dir": str(store.root / "rsi/runs/run_e2e_01/output"),
            "plugin_dir": str(plugin_dir),
        }
    }
    asyncio.run(
        execute_mounted(
            local_job,
            models=_StubModels(),
            subagents=LocalSubagentRunner(_subagent),
        )
    )

    # 4. Poll strategy -> destroys sandbox FIRST, settles output, queues eval/request.json!
    state, strat = driver.poll_strategy(state, spec, now=1020.0)
    assert sandbox.destroyed == ["ARCA-SANDBOX-MOCK-1"]
    assert state.phase == "eval_queued"
    assert strat is not None and len(strat.repo_patches) == 1
    req_raw = store.read_bytes("rsi/runs/run_e2e_01/eval/request.json")
    assert req_raw is not None
    req_payload = json.loads(req_raw.decode("utf-8"))
    assert req_payload["benchmark_mode"] == "after_only"
    assert len(req_payload["repo_patches"]) == 1

    # 5. Simulate Poolab eval worker writing eval/output/comparison.json + result.json.
    comparison = {
        "schema_version": "teamclaw.rsi-comparison/v1",
        "comparison_mode": "after_only",
        "comparison_id": "cmp-e2e-01",
        "baseline_id": "rsi-baseline-init",
        "conditions_sha256": _COND,
        "comparable": True,
        "scope_mode": "repo_scoped",
        "scheduled": 10,
        "scored": 10,
        "unknown_count": 0,
        "policy_violations": 0,
        "in_scope_regression_count": 0,
        "in_scope_resolved_delta": 2,
        "asset_touched_regressions": 0,
        "control_domain_drop": 0,
        "control_domain_total": 0,
    }
    import hashlib

    comp_bytes = (json.dumps(comparison, sort_keys=True) + "\n").encode("utf-8")
    store.write_bytes(
        "rsi/runs/run_e2e_01/eval/output/evaluation/comparison.json", comp_bytes
    )
    store.write_bytes(
        "rsi/runs/run_e2e_01/eval/output/result.json",
        json.dumps(
            {
                "io_mode": "mount_v1",
                "run_id": "run_e2e_01",
                "stage": "evaluate",
                "attempt": 1,
                "ref": "examples/aicoding-benchmark@1.0.0",
                "status": "completed",
                "evaluation_kind": "comparison",
                "report_file": "evaluation/comparison.json",
                "files": {
                    "evaluation/comparison.json": "sha256:"
                    + hashlib.sha256(comp_bytes).hexdigest()
                },
            }
        ).encode("utf-8"),
    )

    # 6. Poll evaluation -> PASS gate -> await_human_pr_approval (L0 ceiling)!
    state, eval_settle = driver.poll_evaluation(
        state, spec, strat.repo_patches, now=1500.0
    )
    assert state.phase == "await_human_pr_approval"
    assert eval_settle is not None and eval_settle.gate is not None
    assert eval_settle.gate.verdict is GateVerdict.PASS
    assert eval_settle.promotion is not None
    assert eval_settle.promotion.action is PromotionAction.MANUAL_APPROVAL_REQUIRED


def test_mount_driver_timeout_destroys_sandbox_and_marks_failed(tmp_path: Path) -> None:
    store = _LocalDirObjectStore(tmp_path / "oss")
    coord, _ = _make_coordinator()
    sandbox = _FakeAsyncSandbox()
    driver = MountRunDriver(coordinator=coord, store=store, sandbox=sandbox)
    spec = MountRunSpec(
        scope="scope-timeout",
        run_id="run_timeout_01",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        max_wall_clock_s=60,
    )
    state = driver.start_strategy(spec, now=1000.0)
    failed_state, settlement = driver.poll_strategy(state, spec, now=2000.0)
    assert failed_state.phase == "failed"
    assert failed_state.error == "strategy_deadline_exceeded"
    assert settlement is None
    assert sandbox.destroyed == ["ARCA-SANDBOX-MOCK-1"]


def test_mount_driver_forwards_outbound_rule_and_runtime_overlay(tmp_path: Path) -> None:
    store = _LocalDirObjectStore(tmp_path / "oss")
    coord, _ = _make_coordinator()
    sandbox = _FakeAsyncSandbox()
    driver = MountRunDriver(coordinator=coord, store=store, sandbox=sandbox)
    outbound = {
        "header_operation_rules": [
            {
                "domains": ["llm-gw.example"],
                "action": "replace",
                "header_name": "x-api-key",
                "value": "team-token",
                "placeholder": "${API-KEY}",
            }
        ]
    }
    sha = "sha256:" + "c" * 64
    spec = MountRunSpec(
        scope="scope-overlay",
        run_id="run_overlay_01",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        allowed_outbound_domains=("llm-gw.example",),
        outbound_operation_rule=outbound,
        runtime_overlay_rel_dir="runtime/0.1.0/abcd",
        runtime_overlay_sha256=sha,
    )
    driver.start_strategy(spec, now=100.0)
    claim = sandbox.started_claims[0]
    assert claim["outbound_operation_rule"] == outbound
    assert claim["runtime_overlay"] == {
        "dir": "/mnt/rsi/shared/runtime/0.1.0/abcd",
        "sha256": sha,
    }

    bad_traversal = MountRunSpec(
        scope="scope-overlay",
        run_id="run_overlay_02",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        runtime_overlay_rel_dir="../escape",
        runtime_overlay_sha256=sha,
    )
    with pytest.raises(ValueError, match="invalid runtime_overlay_rel_dir"):
        driver.start_strategy(bad_traversal, now=100.0)

    missing_sha = MountRunSpec(
        scope="scope-overlay",
        run_id="run_overlay_03",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        runtime_overlay_rel_dir="runtime/0.1.0/abcd",
    )
    with pytest.raises(ValueError, match="runtime_overlay_sha256 is required"):
        driver.start_strategy(missing_sha, now=100.0)


def test_bot_experience_exporter_and_mount_driver_staging(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from agentclaw.community.core.content_store.tree import canonical_tree_bytes
    from agentclaw.community.core.evolution_runs.experience_exporter import (
        BotExperienceSnapshotSpec,
        DefaultBotExperienceExporter,
    )

    class _FakeChatRepo:
        def list_ocb_traces(self, **kwargs):
            return ([{"trace_id": "tr_1", "bot_id": kwargs["bot_id"], "timestamp": "2026-12-15T10:00:00Z"}], 1)

        def list_ocb_observations(self, trace_id: str):
            return [{"trace_id": trace_id, "name": "reply", "output": "hello"}]

    skill_tree = canonical_tree_bytes([("SKILL.md", b"# Helper Skill\n")])

    class _FakeGenomeRegistry:
        def get_revision(self, bot, rev: str):
            return SimpleNamespace(
                id="sha256:" + "c" * 64,
                seq=3,
                spec=SimpleNamespace(
                    persona=[SimpleNamespace(type="soul", digest="sha256:soul")],
                    skills=[SimpleNamespace(origin="local", name="helper", digest="sha256:skill")],
                    model_dump=lambda **kw: {"persona": ["soul"]},
                ),
            )

        def read_content(self, bot, digest: str) -> bytes:
            return b"You are a helpful Bot.\n" if digest == "sha256:soul" else skill_tree

    exporter = DefaultBotExperienceExporter(
        chat_repo=_FakeChatRepo(),  # type: ignore[arg-type]
        genome_registry=_FakeGenomeRegistry(),  # type: ignore[arg-type]
        feedback_loader=lambda spec: [
            {"id": "fb_1", "feedback_type": "thumbs_down", "bot_id": spec.bot_id}
        ],
    )
    store = _LocalDirObjectStore(tmp_path / "oss")
    sandbox = _FakeAsyncSandbox()
    coord, _ = _make_coordinator()
    bot_exp = BotExperienceSnapshotSpec(bot_id="bot-42", owner_id="u-1", days=7, limit=20)
    spec = MountRunSpec(
        scope="bot-42",
        run_id="run_bot_exp_stage",
        profile="bot-rsi@1",
        strategy_ref="examples/bot-exp@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/bot-eval@1.0.0",
        oss_mount_id="OSS_test_bucket",
        bot_experience=bot_exp,
    )

    # Without experience_exporter -> fail closed.
    driver_no_exp = MountRunDriver(coordinator=coord, store=store, sandbox=sandbox)
    with pytest.raises(ValueError, match="experience_exporter"):
        driver_no_exp.start_strategy(spec, now=100.0)

    # With experience_exporter -> sessions, feedback, and parent_genome staged to OSS input/.
    driver = MountRunDriver(
        coordinator=coord,
        store=store,
        sandbox=sandbox,
        experience_exporter=exporter,
    )
    state = driver.start_strategy(spec, now=100.0)
    assert state.phase == "strategy_running"
    sess_raw = store.read_bytes("rsi/runs/run_bot_exp_stage/input/experience/sessions.jsonl")
    assert sess_raw is not None
    sess_rec = json.loads(sess_raw.decode("utf-8").strip())
    assert sess_rec["trace_id"] == "tr_1"
    assert sess_rec["observations"][0]["name"] == "reply"

    fb_raw = store.read_bytes("rsi/runs/run_bot_exp_stage/input/experience/feedback.jsonl")
    assert fb_raw is not None
    assert json.loads(fb_raw.decode("utf-8").strip())["feedback_type"] == "thumbs_down"

    soul_raw = store.read_bytes(
        "rsi/runs/run_bot_exp_stage/input/parent_genome/files/persona/soul"
    )
    assert soul_raw == b"You are a helpful Bot.\n"
    skill_raw = store.read_bytes(
        "rsi/runs/run_bot_exp_stage/input/parent_genome/files/skills/helper/SKILL.md"
    )
    assert skill_raw == b"# Helper Skill\n"


def test_mount_run_loop_service_full_durable_lifecycle_and_zero_db_secrets(
    tmp_path: Path,
) -> None:
    import hashlib

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from agentclaw.community.core.evolution_runs.mount_loop import (
        MountRunLoopService,
        MountRunSubmission,
    )
    from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
    from agentclaw.community.core.repository.implementations.evolution_runs import (
        SqlRunJournal,
    )
    from avernet_evolution.core.evolution_verify.rsi_gate import ComparisonReport

    engine = create_engine("sqlite:///:memory:")
    EvolutionRunModel.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    class _RunDb:
        def orm_session(self):
            return SessionLocal()

        def transactional_orm_session(self):
            from contextlib import contextmanager

            @contextmanager
            def _ctx():
                with SessionLocal() as s:
                    try:
                        yield s
                        s.commit()
                    except Exception:
                        s.rollback()
                        raise

            return _ctx()

    journal = SqlRunJournal(db=_RunDb())  # type: ignore[arg-type]
    loop = MountRunLoopService(journal)
    store = _LocalDirObjectStore(tmp_path / "oss")
    coord, baselines = _make_coordinator()
    baselines.record_baseline(
        BaselineRecord(
            baseline_id="rsi-base-loop-1",
            scope="aicoding-loop",
            status="active",
            source_run_id="init_run",
            conditions_sha256=_COND,
            target_revision="a" * 40,
            target_meta=None,
            bundle_sha256=None,
            knowledge_overlay_sha256=None,
            scheduled=2,
            scored=2,
            resolved=2,
            unknown=0,
            baseline_artifact_uri="rsi/runs/init_run/eval/baseline.json",
        )
    )
    sandbox = _FakeAsyncSandbox()
    driver = MountRunDriver(coordinator=coord, store=store, sandbox=sandbox)

    sub = MountRunSubmission(
        scope="aicoding-loop",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        repo_allowlist=("ocb:docs/**",),
        params={"goal": "improve docs"},
        requested_mode="after_only",
        conditions_sha256=_COND,
        ceiling="none",
        allowed_outbound_domains=("llm-gw.example",),
        operator="owner-1",
    )
    run_id = loop.submit(sub, request_key="req-loop-1")
    # Idempotent replay returns same run_id.
    assert loop.submit(sub, request_key="req-loop-1") == run_id

    # Step 1: claim + start_strategy with dynamic outbound rule (secret must NOT land in DB).
    secret_tok = "super-secret-team-token"
    row1 = loop.step_scope(
        "aicoding-loop",
        driver=driver,
        store=store,
        outbound_rule_builder=lambda _spec: {
            "header_operation_rules": [
                {
                    "domains": ["llm-gw.example"],
                    "action": "replace",
                    "header_name": "x-api-key",
                    "value": secret_tok,
                    "placeholder": "${API-KEY}",
                }
            ]
        },
        now=1000.0,
    )
    assert row1 is not None and row1["state"] == "running"
    assert row1["payload"]["phase"] == "strategy_running"
    assert secret_tok not in json.dumps(row1["payload"])
    assert (
        sandbox.started_claims[0]["outbound_operation_rule"]["header_operation_rules"][0][
            "value"
        ]
        == secret_tok
    )

    # Simulate completed strategy output + report.md + repo patch in OSS.
    out_prefix = f"rsi/runs/{run_id}/output"
    store.write_bytes(f"{out_prefix}/artifacts/report.md", b"# RSI Daily Report\nAll good.\n")
    summary_bytes = b'{"metrics":{"tasks_judged":1.0},"summary":"1 candidate"}\n'
    store.write_bytes(f"{out_prefix}/summary.json", summary_bytes)
    diff_bytes = b"diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1 +1 @@\n-old\n+new\n"
    store.write_bytes(f"{out_prefix}/candidate/patches/00_ocb.diff", diff_bytes)
    base_sha = "b" * 40
    # Inject frozen repo SHA into persisted mount_state so verification matches.
    row1["payload"]["mount_state"]["frozen_repos"] = {
        "ocb": {"sha": base_sha, "bundle": f"repos/ocb/{base_sha}.bundle"}
    }
    journal.move(row1, "running", row1["payload"])
    patches_json = json.dumps(
        {
            "patches": [
                {
                    "repo": "ocb",
                    "base_sha": base_sha,
                    "unified_diff": diff_bytes.decode(),
                    "changed_paths": ["docs/a.md"],
                    "rationale": "Improve docs",
                    "evidence": ["t1"],
                    "diff_file": "candidate/patches/00_ocb.diff",
                }
            ]
        }
    ).encode()
    store.write_bytes(f"{out_prefix}/candidate/repo_patches.json", patches_json)
    result_doc = {
        "io_mode": "mount_v1",
        "run_id": run_id,
        "stage": "strategy",
        "attempt": 1,
        "ref": "examples/aicoding-rsi@1.0.0",
        "status": "completed",
        "candidate": {"candidate_id": "cand-1", "kind": "repo_patch"},
        "files": {
            "summary.json": "sha256:" + hashlib.sha256(summary_bytes).hexdigest(),
            "candidate/patches/00_ocb.diff": "sha256:" + hashlib.sha256(diff_bytes).hexdigest(),
            "candidate/repo_patches.json": "sha256:" + hashlib.sha256(patches_json).hexdigest(),
            "artifacts/report.md": "sha256:"
            + hashlib.sha256(b"# RSI Daily Report\nAll good.\n").hexdigest(),
        },
    }
    store.write_bytes(f"{out_prefix}/result.json", json.dumps(result_doc).encode())
    store.write_bytes(
        f"{out_prefix}/status.json",
        json.dumps({"status": "completed", "run_id": run_id}).encode(),
    )

    # Step 2: poll_strategy -> settles strategy, captures report.md, enqueues eval.
    row2 = loop.step_scope("aicoding-loop", driver=driver, store=store, now=1020.0)
    assert row2 is not None and row2["state"] == "running"
    assert row2["payload"]["phase"] == "eval_queued"
    assert "# RSI Daily Report" in row2["payload"]["report_md"]

    # Simulate completed Poolab comparison output.
    eval_prefix = f"rsi/runs/{run_id}/eval/output"
    cmp_bytes = (
        ComparisonReport(
            comparison_mode="after_only",
            comparison_id="cmp-loop-1",
            conditions_sha256=_COND,
            baseline_id="rsi-base-loop-1",
            comparable=True,
            scope_mode="full",
            scheduled=2,
            scored=2,
            unknown_count=0,
            policy_violations=0,
            in_scope_regression_count=0,
            in_scope_resolved_delta=1,
            asset_touched_regressions=0,
            control_domain_drop=0,
            control_domain_total=0,
        ).model_dump_json()
        + "\n"
    ).encode()
    store.write_bytes(f"{eval_prefix}/evaluation/comparison.json", cmp_bytes)
    eval_result = {
        "io_mode": "mount_v1",
        "stage": "evaluate",
        "run_id": run_id,
        "ref": "examples/aicoding-benchmark@1.0.0",
        "attempt": 1,
        "status": "completed",
        "evaluation_kind": "comparison",
        "report_file": "evaluation/comparison.json",
        "files": {
            "evaluation/comparison.json": "sha256:" + hashlib.sha256(cmp_bytes).hexdigest()
        },
    }
    store.write_bytes(f"{eval_prefix}/result.json", json.dumps(eval_result).encode())

    # Step 3: poll_evaluation -> PASS + L0 manual approval required -> completed.
    row3 = loop.step_scope("aicoding-loop", driver=driver, store=store, now=1050.0)
    assert row3 is not None and row3["state"] == "completed"
    assert row3["payload"]["phase"] == "await_human_pr_approval"
    assert row3["payload"]["gate"]["verdict"] == "PASS"
    assert row3["payload"]["promotion"]["action"] == "manual_approval_required"

    # Step 4: record human L0 approval atomically.
    review = loop.record_human_review(
        "aicoding-loop",
        run_id,
        operator="owner-1",
        decision="approve",
        reason="LGTM after reviewing report.md and diff",
    )
    assert review["decision"] == "approve"
    assert review["operator"] == "owner-1"
