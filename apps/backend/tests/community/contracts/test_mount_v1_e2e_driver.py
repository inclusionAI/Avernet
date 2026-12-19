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
                revision=SimpleNamespace(id="sha256:" + "c" * 64, seq=3),
                spec=SimpleNamespace(
                    persona=[SimpleNamespace(type="soul", digest="sha256:soul")],
                    skills=[SimpleNamespace(origin="local", name="helper", digest="sha256:skill")],
                    to_json=lambda: {"persona": ["soul"]},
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


@pytest.mark.parametrize("case", ["verified", "missing_digest", "wrong_kind", "shared_session", "baseline", "tampered"])
def test_paired_bot_run_only_hands_verified_genome_to_host(tmp_path: Path, case: str) -> None:
    import hashlib
    from types import SimpleNamespace
    from unittest.mock import Mock

    from agentclaw.community.core.evolution_runs.experience_exporter import DefaultBotExperienceExporter
    from agentclaw.community.core.evolution_runs.mount_loop import MountRunLoopService, MountRunSubmission
    from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
    from agentclaw.community.core.repository.implementations.evolution_runs import SqlRunJournal

    engine = create_engine("sqlite:///:memory:")
    EvolutionRunModel.__table__.create(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    journal = SqlRunJournal(SimpleNamespace(orm_session=sessions, transactional_orm_session=sessions.begin))
    loop = MountRunLoopService(journal)
    store = _LocalDirObjectStore(tmp_path / "oss")
    sandbox = _FakeAsyncSandbox()
    registry = Mock()
    registry.get_revision.return_value = SimpleNamespace(
        revision=SimpleNamespace(id="sha256:" + "c" * 64, seq=1),
        spec=SimpleNamespace(persona=[
            SimpleNamespace(type="SOUL.md", digest="soul"),
            SimpleNamespace(type="USER.md", digest="private"),
        ]),
    )
    registry.read_content.return_value = b"Be helpful."
    driver = MountRunDriver(
        coordinator=_make_coordinator()[0], store=store, sandbox=sandbox,
        experience_exporter=DefaultBotExperienceExporter(genome_registry=registry),
    )
    spec = MountRunSubmission(
        scope="bot-goal", profile="bot-goal@1", strategy_ref="examples/bot-goal-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/bot-eval@1.0.0", oss_mount_id="OSS_test_bucket",
        bot_experience={"bot_id": "target", "owner_id": "owner", "persona_only": "persona/SOUL.md"},
        bot_eval_cases=({"prompt": "held-out question", "keywords": ["answer"]},),
        conditions_sha256=_COND,
    )
    # A previous run in the same scope is not this Bot's parent.
    journal.submit(spec.scope, "other", "other", {"io_mode": "mount_v1"}, 300)
    other = journal.claim(spec.scope)
    journal.move(other, "completed", other["payload"] | {"gate": {"verdict": "FAIL"}})
    rid = loop.submit(spec, request_key="goal")
    root = f"rsi/runs/{rid}"
    started = loop.step_scope(spec.scope, driver=driver, store=store, now=100)
    assert started["payload"]["phase"] == "strategy_running"
    assert store.read_bytes(f"{root}/input/state/evaluations/latest.json") is None
    assert store.read_bytes(f"{root}/input/parent_genome/files/persona/SOUL.md") == b"Be helpful."
    assert registry.read_content.call_count == 1
    assert "held-out question" not in json.dumps(sandbox.started_claims)

    patch = b'{"ops":[]}'
    digest = "sha256:" + hashlib.sha256(patch).hexdigest()
    path = "candidate/genome_patch.json"
    store.write_bytes(f"{root}/output/{path}", patch)
    result = {
        "io_mode": "mount_v1", "run_id": rid, "ref": spec.strategy_ref, "status": "completed",
        "candidate": {"kind": "repo_patch" if case == "wrong_kind" else "genome", "patch_sha256": "untrusted"},
        "files": {} if case == "missing_digest" else {path: digest},
    }
    store.write_bytes(f"{root}/output/result.json", json.dumps(result).encode())
    store.write_bytes(f"{root}/output/status.json", b'{"status":"completed"}')
    row = loop.step_scope(spec.scope, driver=driver, store=store, now=101)
    assert store.read_bytes(f"{root}/eval/request.json") is None
    if case in ("verified", "shared_session", "baseline", "tampered"):
        assert row["payload"]["phase"] == "eval_queued"
        assert row["payload"]["candidate"]["patch_sha256"] == digest
        assert row["payload"]["mount_state"]["benchmark_mode"] == "paired"
    else:
        assert row["state"] == "failed"
        assert "verified Genome" in row["payload"]["error"]
        return

    from avernet_evolution.core.evolution_verify.rsi_gate import ComparisonReport

    with pytest.raises(ValueError, match="not awaiting human approval"):
        loop.record_human_review(spec.scope, rid, operator="owner", decision="approve", reason="early")
    report = ComparisonReport(
        comparison_mode="paired", comparison_id=f"baas-eval-{rid}", conditions_sha256=_COND,
        baseline_id=None, comparable=True, scope_mode="full", scheduled=1, scored=1,
        unknown_count=0, policy_violations=0, in_scope_regression_count=0,
        in_scope_resolved_delta=1, asset_touched_regressions=0, control_domain_drop=0, control_domain_total=0,
    )
    pair = {
        role: {
            "revision": role, "tag": f"eval-{role}", "binding_id": index, "device_sha256": f"device-{role}",
            "cases": [{"case_id": "0", "passed": index == 2, "session_sha256": "same" if case == "shared_session" else role}],
        }
        for index, role in enumerate(("parent", "candidate"), 1)
    }
    files = {}
    for name, body in (("comparison", report.model_dump_json()), ("pair", json.dumps(pair))):
        key = f"evaluation/{name}.json"
        files[key] = "sha256:" + hashlib.sha256(body.encode()).hexdigest()
        store.write_bytes(f"{root}/eval/output/{key}", body.encode())
    journal.move(row, "running", row["payload"] | {
        "parent_revision": "parent", "candidate_revision": "candidate", "bot_eval_pair": pair,
        "comparison": report.model_dump(mode="json"), "evidence": files,
    })
    marker = {
        "io_mode": "mount_v1", "run_id": rid, "ref": spec.evaluator_ref, "stage": "evaluate",
        "status": "completed", "evaluation_kind": "baseline" if case == "baseline" else "comparison",
        "report_file": "evaluation/comparison.json", "files": files,
    }
    store.write_bytes(f"{root}/eval/output/result.json", json.dumps(marker).encode())
    if case == "tampered":
        store.write_bytes(f"{root}/eval/output/evaluation/pair.json", b"{}")
    settled = loop.step_scope(spec.scope, driver=driver, store=store, now=102)
    if case == "verified":
        assert settled["state"] == "completed"
        assert settled["payload"]["phase"] == "await_human_approval"
        assert settled["payload"]["promotion"]["auto_apply"] is False
        assert "review" not in settled["payload"]
    else:
        assert settled["state"] == "failed"
        assert "promotion" not in settled["payload"]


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


def test_local_two_round_aicoding_rsi_eval_fail_feedback_then_pass_and_deliver(
    tmp_path: Path,
) -> None:
    """Full local reproduction of the 2-round aicoding-rsi loop:

    Round 1: read Dima archive + frozen git bundle -> strategy produces Candidate 1
             -> Poolab returns FAIL (score did not improve) -> DO_NOT_PROMOTE.
    Round 2: control plane injects Round 1 eval feedback (state/evaluations/latest.json)
             -> strategy skips cached Judge (tasks_judged=0, tasks_skipped=1),
             reads prior FAIL feedback, produces revised Candidate 2
             -> Poolab returns PASS -> L0 human approve -> host-side git apply + baseline roll.
    """
    import asyncio
    import hashlib
    import shutil
    import subprocess
    from contextlib import contextmanager

    from avernet_evolution.core.evolution_strategy import LocalSubagentRunner
    from avernet_evolution.core.evolution_verify.rsi_gate import ComparisonReport
    from avernet_evolution.plugins.mount_step import execute_mounted
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from agentclaw.community.core.evolution_runs.mount_loop import (
        MountRunLoopService,
        MountRunSubmission,
    )
    from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
    from agentclaw.community.core.evolution_runs.repo_delivery import (
        verify_and_apply_repo_patch,
    )
    from agentclaw.community.core.repository.implementations.evolution_runs import (
        SqlRunJournal,
    )

    # 1. Prepare local OSS store, real git repo + bundle, Dima task archive, and Tier 1 plugin.
    store = _LocalDirObjectStore(tmp_path / "oss")
    repo_src = tmp_path / "src_ocb"
    repo_src.mkdir()
    subprocess.run(["git", "init", "--quiet", str(repo_src)], check=True)
    skill_file = repo_src / "autocoding/skills/teamclaw-implement/SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("# Implement Skill\nFollow standard steps.\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_src), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_src),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@local",
            "commit",
            "--quiet",
            "-m",
            "init",
        ],
        check=True,
    )
    base_sha = subprocess.check_output(
        ["git", "-C", str(repo_src), "rev-parse", "HEAD"], text=True
    ).strip()

    bundle_path = store.root / f"rsi/shared/repos/ocb/{base_sha}.bundle"
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo_src), "bundle", "create", str(bundle_path), "--all"],
        check=True,
        capture_output=True,
    )
    store.write_bytes(
        "rsi/shared/repos/latest.json",
        json.dumps({"ocb": {"sha": base_sha, "bundle": f"repos/ocb/{base_sha}.bundle"}}).encode(),
    )

    task_dir = store.root / "rsi/shared/aicoding/tasks/agentclaw/W26001113566/D1001"
    task_dir.mkdir(parents=True)
    (task_dir / "task.json").write_text(
        json.dumps(
            {
                "app": "agentclaw",
                "space_id": "W26001113566",
                "dima_id": "D1001",
                "title": "Fix missing check in implement skill",
                "current": {"status": "Closed", "terminal_review_eligible": True},
            }
        ),
        encoding="utf-8",
    )
    (task_dir / "dima.json").write_text(
        json.dumps({"id": "D1001", "feedback": "Please verify tests before PR"}),
        encoding="utf-8",
    )

    plugin_dir = store.root / "rsi/plugins/strategy/examples/aicoding-rsi/1.0.0/bundle"
    _, plugin_sha, _ = stage_plugin_bundle(_AICODING_STRATEGY_DIR, plugin_dir)

    # 2. Initialize SQLite RunJournal + MountRunCoordinator + active Baseline.
    run_engine = create_engine("sqlite:///:memory:")
    EvolutionRunModel.metadata.create_all(run_engine)
    RunSession = sessionmaker(bind=run_engine, expire_on_commit=False)

    class _RunDb:
        def orm_session(self):
            return RunSession()

        def transactional_orm_session(self):
            @contextmanager
            def _ctx():
                with RunSession() as s:
                    try:
                        yield s
                        s.commit()
                    except Exception:
                        s.rollback()
                        raise

            return _ctx()

    journal = SqlRunJournal(db=_RunDb())  # type: ignore[arg-type]
    loop = MountRunLoopService(journal)
    coord, baselines = _make_coordinator()
    baselines.record_baseline(
        BaselineRecord(
            baseline_id="rsi-base-2round",
            scope="aicoding-2round",
            status="active",
            source_run_id="bootstrap_0",
            conditions_sha256=_COND,
            target_revision=base_sha,
            target_meta={"repos": {"ocb": base_sha}},
            bundle_sha256=None,
            knowledge_overlay_sha256=None,
            scheduled=2,
            scored=2,
            resolved=1,
            unknown=0,
            baseline_artifact_uri="rsi/runs/bootstrap_0/eval/baseline.json",
        )
    )
    sandbox = _FakeAsyncSandbox()
    driver = MountRunDriver(coordinator=coord, store=store, sandbox=sandbox)

    seen_synth_inputs: list[dict] = []
    seen_opt_prompts: list[str] = []

    def _run_mounted_strategy_locally(run_id: str, round_no: int) -> None:
        class _Models:
            async def complete(self, *, messages, model=None, max_tokens=4096) -> Completion:
                user_payload = json.loads(messages[-1]["content"])
                seen_synth_inputs.append(user_payload)
                return Completion(
                    text=json.dumps(
                        {
                            "selected": {
                                "title": f"Round {round_no} skill refinement",
                                "rationale": f"Round {round_no}: enforce test check in implement skill.",
                                "repos": ["ocb"],
                                "task_keys": ["agentclaw/W26001113566/D1001"],
                                "scope_mode": "repo_scoped",
                                "instructions": f"Apply round {round_no} fix to SKILL.md",
                            }
                        }
                    ),
                    model="stub",
                    cost_usd=0.01,
                )

        async def _subagent(role, prompt, workdir, read_only, max_turns):
            if role == "judge":
                return SubagentResult(
                    role="judge",
                    exit_status=ExitStatus.COMPLETED,
                    text="Deviation: agent skipped unit test verification before opening PR.",
                )
            if role == "optimizer":
                seen_opt_prompts.append(prompt)
                assert workdir is not None and not read_only
                target = workdir / "autocoding/skills/teamclaw-implement/SKILL.md"
                if round_no == 1:
                    target.write_text("# Implement Skill\nBad over-broad rule.\n", encoding="utf-8")
                else:
                    target.write_text(
                        "# Implement Skill\nFollow standard steps.\nAlways run unit tests before PR.\n",
                        encoding="utf-8",
                    )
                return SubagentResult(role="optimizer", exit_status=ExitStatus.COMPLETED, text="patched")
            return SubagentResult(
                role="reviewer",
                exit_status=ExitStatus.COMPLETED,
                text=json.dumps({"approved": True, "notes": f"round {round_no} verified"}),
            )

        job = {
            "io_mode": "mount_v1",
            "profile": "aicoding-rsi@1",
            "stage": "strategy",
            "run_id": run_id,
            "attempt": 1,
            "ref": "examples/aicoding-rsi@1.0.0",
            "paths": {
                "shared_dir": str(store.root / "rsi/shared"),
                "run_input_dir": str(store.root / f"rsi/runs/{run_id}/input"),
                "work_dir": str(tmp_path / f"work_{run_id}"),
                "output_dir": str(store.root / f"rsi/runs/{run_id}/output"),
                "plugin_dir": str(plugin_dir),
            },
            "plugin_sha256": plugin_sha,
            "frozen": {"repos": {"ocb": {"sha": base_sha, "bundle": f"repos/ocb/{base_sha}.bundle"}}},
            "mutation_scope": {"repo_allowlist": ["ocb:autocoding/skills/**/*.md"], "repo_pins": []},
            "params": {"max_themes": 1},
        }
        receipt = asyncio.run(
            execute_mounted(job, models=_Models(), subagents=LocalSubagentRunner(_subagent))
        )
        assert receipt["status"] == "ok"

    def _write_poolab_comparison(
        run_id: str, *, regressions: int, asset_touched_reg: int, delta: int
    ) -> None:
        eval_prefix = f"rsi/runs/{run_id}/eval/output"
        cmp_bytes = (
            ComparisonReport(
                comparison_mode="after_only",
                comparison_id=f"cmp-{run_id}",
                conditions_sha256=_COND,
                baseline_id="rsi-base-2round",
                comparable=True,
                scope_mode="repo_scoped",
                scheduled=2,
                scored=2,
                unknown_count=0,
                policy_violations=0,
                in_scope_regression_count=regressions,
                in_scope_resolved_delta=delta,
                asset_touched_regressions=asset_touched_reg,
                control_domain_drop=0,
                control_domain_total=0,
            ).model_dump_json(indent=2)
            + "\n"
        ).encode("utf-8")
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
        store.write_bytes(f"{eval_prefix}/result.json", json.dumps(eval_result).encode("utf-8"))

    sub = MountRunSubmission(
        scope="aicoding-2round",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        plugin_remote_dir="/rsi/plugins/strategy/examples/aicoding-rsi/1.0.0/bundle",
        plugin_sha256=plugin_sha,
        repo_allowlist=("ocb:autocoding/skills/**/*.md",),
        params={"max_themes": 1},
        requested_mode="after_only",
        conditions_sha256=_COND,
        ceiling="none",
        operator="owner-1",
        max_rounds=3,
        max_no_improve_rounds=2,
    )

    # === ROUND 1: Submit ONCE -> Strategy -> Poolab FAIL -> Auto-enqueue Round 2 ===
    r1_id = loop.submit(sub, request_key="auto-loop-1")
    r1 = loop.step_scope("aicoding-2round", driver=driver, store=store, now=1000.0)
    assert r1 is not None and r1["payload"]["phase"] == "strategy_running"

    _run_mounted_strategy_locally(r1_id, round_no=1)
    r1 = loop.step_scope("aicoding-2round", driver=driver, store=store, now=1020.0)
    assert r1 is not None and r1["payload"]["phase"] == "eval_queued"
    assert r1["payload"]["summary"]["metrics"]["tasks_judged"] == 1.0
    assert store.read_bytes(f"rsi/runs/{r1_id}/eval/request.json") is not None

    # Poolab evaluates Candidate 1: score did NOT improve (causal 1->0 regression -> FAIL).
    _write_poolab_comparison(r1_id, regressions=1, asset_touched_reg=1, delta=-1)
    r1_done = loop.step_scope("aicoding-2round", driver=driver, store=store, now=1060.0)
    assert r1_done is not None and r1_done["state"] == "completed"
    assert r1_done["payload"]["gate"]["verdict"] == "FAIL"
    assert r1_done["payload"]["promotion"]["action"] == "do_not_promote"
    assert r1_done["payload"]["loop_status"] == "continued_next_round"
    r2_id = r1_done["payload"]["next_round_run_id"]
    assert r2_id and r2_id != r1_id

    # === ROUND 2 (Auto-enqueued!): Skip Judge -> Revised Candidate 2 -> PASS ===
    r2 = loop.step_scope("aicoding-2round", driver=driver, store=store, now=2000.0)
    assert r2 is not None and r2["id"] == r2_id
    assert r2["payload"]["phase"] == "strategy_running"
    assert r2["payload"]["round_index"] == 2
    assert r2["payload"]["prior_evaluation_run_id"] == r1_id
    # Confirm control plane staged Round 1 eval feedback + history into Round 2 OSS input!
    eval_fb_raw = store.read_bytes(f"rsi/runs/{r2_id}/input/state/evaluations/latest.json")
    assert eval_fb_raw is not None
    assert len(json.loads(eval_fb_raw.decode("utf-8"))["history"]) == 1

    _run_mounted_strategy_locally(r2_id, round_no=2)
    r2 = loop.step_scope("aicoding-2round", driver=driver, store=store, now=2020.0)
    assert r2 is not None and r2["payload"]["phase"] == "eval_queued"
    # Zero redundant Judge calls on Round 2, yet strategy still produced Candidate 2 using feedback!
    assert r2["payload"]["summary"]["metrics"]["tasks_judged"] == 0.0
    assert r2["payload"]["summary"]["metrics"]["tasks_skipped"] == 1.0
    assert seen_synth_inputs[-1]["prior_evaluation"]["gate"]["verdict"] == "FAIL"
    assert "Prior evaluation feedback" in seen_opt_prompts[-1]

    # Poolab evaluates Candidate 2: score improved (+1 resolved, 0 regressions -> PASS).
    _write_poolab_comparison(r2_id, regressions=0, asset_touched_reg=0, delta=1)
    r2_done = loop.step_scope("aicoding-2round", driver=driver, store=store, now=2060.0)
    assert r2_done is not None and r2_done["state"] == "completed"
    assert r2_done["payload"]["gate"]["verdict"] == "PASS"
    assert r2_done["payload"]["promotion"]["action"] == "manual_approval_required"
    assert r2_done["payload"]["phase"] == "await_human_pr_approval"

    # Human approves -> host-side git apply + rolling active baseline.
    review = loop.record_human_review(
        "aicoding-2round",
        r2_id,
        operator="owner-1",
        decision="approve",
        reason="Round 2 resolved +1 with 0 regressions",
    )
    assert review["decision"] == "approve"

    patch_dict = r2_done["payload"]["repo_patches"][0]
    from avernet_evolution.core.evolution_strategy.models import RepoPatch

    winning_patch = RepoPatch(
        repo=patch_dict["repo"],
        base_sha=patch_dict["base_sha"],
        unified_diff=patch_dict["unified_diff"],
        changed_paths=tuple(patch_dict["changed_paths"]),
        rationale=patch_dict["rationale"],
        evidence=tuple(patch_dict["evidence"]),
        bundle_sha256=patch_dict.get("bundle_sha256"),
    )
    new_sha, delivered_dir = verify_and_apply_repo_patch(
        repo_src,
        winning_patch,
        branch_name="rsi/round2-winner",
        commit_message="rsi: apply Round 2 winning candidate",
    )
    try:
        assert "Always run unit tests before PR." in (
            delivered_dir / "autocoding/skills/teamclaw-implement/SKILL.md"
        ).read_text(encoding="utf-8")
        rolled = coord.roll_active_baseline_after_merge(
            scope="aicoding-2round",
            run_id=r2_id,
            baseline_id="rsi-base-2round-v2",
            conditions_sha256=_COND,
            target_revision=new_sha,
            target_meta={"repos": {"ocb": new_sha}},
            bundle_sha256=None,
            knowledge_overlay_sha256=None,
            scheduled=2,
            scored=2,
            resolved=2,
            unknown=0,
            artifact_uri=f"rsi/runs/{r2_id}/eval/output/evaluation/comparison.json",
        )
        assert rolled.status == "active" and rolled.resolved == 2
        assert baselines.get_active("aicoding-2round").baseline_id == "rsi-base-2round-v2"
    finally:
        shutil.rmtree(delivered_dir, ignore_errors=True)

    # === CIRCUIT BREAKER CHECK: stop at max_no_improve_rounds=1 (never infinite-loop) ===
    baselines.record_baseline(
        BaselineRecord(
            baseline_id="rsi-base-cb",
            scope="aicoding-cb",
            status="active",
            source_run_id="bootstrap_cb",
            conditions_sha256=_COND,
            target_revision=base_sha,
            target_meta={"repos": {"ocb": base_sha}},
            bundle_sha256=None,
            knowledge_overlay_sha256=None,
            scheduled=2,
            scored=2,
            resolved=1,
            unknown=0,
            baseline_artifact_uri="rsi/runs/bootstrap_cb/eval/baseline.json",
        )
    )
    cb_sub = MountRunSubmission(
        scope="aicoding-cb",
        profile="aicoding-rsi@1",
        strategy_ref="examples/aicoding-rsi@1.0.0",
        strategy_image="registry.test/rsi/base@sha256:" + "a" * 64,
        evaluator_ref="examples/aicoding-benchmark@1.0.0",
        oss_mount_id="OSS_test_bucket",
        plugin_remote_dir="/rsi/plugins/strategy/examples/aicoding-rsi/1.0.0/bundle",
        plugin_sha256=plugin_sha,
        repo_allowlist=("ocb:autocoding/skills/**/*.md",),
        params={"max_themes": 1},
        requested_mode="after_only",
        conditions_sha256=_COND,
        ceiling="none",
        operator="owner-1",
        max_rounds=5,
        max_no_improve_rounds=1,
    )
    cb_id = loop.submit(cb_sub, request_key="cb-1")
    loop.step_scope("aicoding-cb", driver=driver, store=store, now=3000.0)
    _run_mounted_strategy_locally(cb_id, round_no=1)
    loop.step_scope("aicoding-cb", driver=driver, store=store, now=3020.0)
    _write_poolab_comparison(cb_id, regressions=1, asset_touched_reg=1, delta=-1)
    cb_done = loop.step_scope("aicoding-cb", driver=driver, store=store, now=3060.0)
    assert cb_done is not None and cb_done["state"] == "completed"
    assert cb_done["payload"]["loop_status"] == "stopped:max_no_improve_rounds_reached"
    assert "next_round_run_id" not in cb_done["payload"]
    # No further queued run exists for this scope.
    assert loop.step_scope("aicoding-cb", driver=driver, store=store, now=3100.0) is None
