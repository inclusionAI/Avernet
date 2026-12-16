"""Contract tests for ac_evolution_baseline DDL/ORM, RepoPRDelivery applier, and MountRunCoordinator."""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest
from avernet_evolution.core.evolution_strategy import (
    Completion,
    ExitStatus,
    LocalSubagentRunner,
    RepoMutationScope,
    SubagentResult,
)
from avernet_evolution.core.evolution_verify.rsi_gate import (
    BenchmarkMode,
    GateVerdict,
    PromotionAction,
    PromotionCeiling,
)
from avernet_evolution.plugins.mount_step import execute_mounted
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.base import Base
from agentclaw.community.core.evolution_runs.baseline_orm import EvolutionBaselineModel
from agentclaw.community.core.evolution_runs.baseline_protocol import BaselineRecord
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    MountRunCoordinator,
)
from agentclaw.community.core.evolution_runs.repo_delivery import (
    verify_and_apply_repo_patch,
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

_SQL_FILE = (
    Path(__file__).resolve().parents[3] / "sql/2026_12_10_evolution_baseline.sql"
)
_AICODING_STRATEGY_DIR = (
    Path(__file__).resolve().parents[4]
    / "evolution/examples/image-strategies/aicoding-rsi"
)
_AICODING_EVAL_DIR = (
    Path(__file__).resolve().parents[4]
    / "evolution/examples/image-evaluators/aicoding-benchmark"
)
_FORBIDDEN_TYPES = {"bit", "float", "double", "datetime", "enum", "set"}
_COND = "c" * 64


class _SqliteDb:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            self._engine,
            tables=[
                EvolutionTaskIndexModel.__table__,
                EvolutionBaselineModel.__table__,
            ],
        )
        self._session_factory = sessionmaker(bind=self._engine)

    @contextmanager
    def orm_session(self):
        session = self._session_factory()
        try:
            yield session
        finally:
            session.close()

    @contextmanager
    def transactional_orm_session(self):
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def test_baseline_ddl_matches_orm_and_oceanbase_rules() -> None:
    body = "\n".join(
        line
        for line in _SQL_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("--")
    )
    match = re.search(r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+`(\w+)`\s*\(", body)
    assert match is not None and match.group(1) == EvolutionBaselineModel.__tablename__

    columns: dict[str, str] = {}
    indexes: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(("UNIQUE KEY", "KEY ")):
            indexes.append(stripped)
            continue
        col_match = re.match(r"^\s*`(\w+)`\s+(.+?),?$", line)
        if col_match and not stripped.startswith(("PRIMARY", "UNIQUE", "KEY")):
            columns[col_match.group(1)] = col_match.group(2).strip()

    orm_cols = [c.name for c in EvolutionBaselineModel.__table__.columns]
    assert sorted(columns) == sorted(orm_cols)
    assert "gmt_create" in columns and "gmt_modified" in columns
    assert re.search(r"on\s+update\s+current_timestamp", columns["gmt_modified"], re.I)

    tail = body.rsplit(")", 1)[-1]
    assert re.search(r"COMMENT\s*=\s*'[^']+'", tail)
    assert "ENGINE=" not in tail.upper()
    for name, decl in columns.items():
        assert re.search(r"COMMENT\s+'[^']+'", decl), name
        assert decl.split()[0].lower().split("(")[0] not in _FORBIDDEN_TYPES, name
    for idx in indexes:
        assert re.search(r"\bGLOBAL\b", idx), idx


def test_baseline_repository_enforces_clean_active_and_retires_previous() -> None:
    repo = SqlEvolutionBaselineRepository(_SqliteDb())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown == 0"):
        repo.record_baseline(
            BaselineRecord(
                baseline_id="b-bad",
                scope="s1",
                status="active",
                source_run_id="r1",
                conditions_sha256=_COND,
                scheduled=50,
                scored=50,
                resolved=40,
                unknown=2,
                baseline_artifact_uri="eval/b-bad.json",
            )
        )

    b1 = repo.record_baseline(
        BaselineRecord(
            baseline_id="b-1",
            scope="s1",
            status="active",
            source_run_id="r1",
            conditions_sha256=_COND,
            scheduled=50,
            scored=50,
            resolved=42,
            unknown=0,
            baseline_artifact_uri="eval/b-1.json",
        )
    )
    assert repo.get_active("s1") == b1

    b2 = repo.record_baseline(
        BaselineRecord(
            baseline_id="b-2",
            scope="s1",
            status="active",
            source_run_id="r2",
            conditions_sha256=_COND,
            scheduled=50,
            scored=50,
            resolved=45,
            unknown=0,
            baseline_artifact_uri="eval/b-2.json",
        )
    )
    assert repo.get_active("s1") == b2
    assert repo.get("s1", "b-1").status == "retired"  # type: ignore[union-attr]


def test_full_multi_round_coordinator_bootstrap_after_only_delivery_and_rolling_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(_AICODING_STRATEGY_DIR))
    monkeypatch.syspath_prepend(str(_AICODING_EVAL_DIR))

    db = _SqliteDb()
    task_repo = SqlEvolutionTaskIndexRepository(db)  # type: ignore[arg-type]
    base_repo = SqlEvolutionBaselineRepository(db)  # type: ignore[arg-type]
    coord = MountRunCoordinator(task_repo, base_repo)
    scope_id = "scope_aicoding"

    # Build a real ocb repo & bundle
    shared = tmp_path / "shared"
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
    bundle = shared / "repos/ocb" / f"{sha}.bundle"
    bundle.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "-C", str(src), "bundle", "create", str(bundle), "HEAD"],
        check=True,
        capture_output=True,
    )

    # Seed one terminal task
    tdir = shared / "aicoding/tasks/agentclaw/W1/D777"
    sdir = tdir / "sessions/s1/20261210T000000Z"
    sdir.mkdir(parents=True)
    (tdir / "task.json").write_text(
        json.dumps(
            {
                "app": "agentclaw",
                "space_id": "W1",
                "dima_id": "D777",
                "title": "End-to-end RSI check",
                "current": {"status": "Closed", "terminal_review_eligible": True},
                "prs": [],
                "sessions": ["s1"],
            }
        )
    )
    (tdir / "dima.json").write_text('{"feedback": "Add engine doc"}\n')
    with gzip.open(sdir / "rollout.jsonl.gz", "wb") as gz:
        gz.write(b"{}\n")

    # --- Round 1: No baseline yet -> run baseline_bootstrap ---
    ev1_in, ev1_out = tmp_path / "ev1_in", tmp_path / "ev1_out"
    ev1_in.mkdir()
    (ev1_in / "evaluation_override.json").write_text(
        json.dumps(
            {
                "baseline_id": "rsi-baseline-r1",
                "status": "active",
                "conditions_sha256": _COND,
                "scheduled": 50,
                "scored": 50,
                "resolved": 40,
                "unknown": 0,
            }
        )
    )
    asyncio.run(
        execute_mounted(
            {
                "io_mode": "mount_v1",
                "profile": "aicoding-rsi@1",
                "stage": "evaluate",
                "run_id": "run_r1",
                "attempt": 1,
                "ref": "examples/aicoding-benchmark@1.0.0",
                "paths": {
                    "shared_dir": str(shared),
                    "run_input_dir": str(ev1_in),
                    "work_dir": str(tmp_path / "ev1_work"),
                    "output_dir": str(ev1_out),
                },
                "params": {"benchmark_mode": "baseline_bootstrap"},
            },
            manifest_path=_AICODING_EVAL_DIR / "evaluator.json",
        )
    )
    settle_b1 = coord.settle_evaluation_output(
        scope=scope_id,
        run_id="run_r1",
        output_dir=ev1_out,
        expected_ref="examples/aicoding-benchmark@1.0.0",
        ceiling=PromotionCeiling.LOW_RISK_AUTO_PR,
        repo_patches=(),
        target_revision=sha,
        target_meta={"repos": {"ocb": sha}},
    )
    assert settle_b1.kind == "baseline" and settle_b1.baseline is not None
    assert settle_b1.baseline.status == "active"

    # --- Round 2: Strategy runs, persists task index, selects after_only, evaluates PASS, delivers PR & rolls baseline ---
    r2_in, r2_out = tmp_path / "r2_in", tmp_path / "r2_out"
    coord.prepare_strategy_input(scope_id, r2_in)

    class _Models:
        async def complete(
            self, *, messages, model=None, max_tokens=4096
        ) -> Completion:
            return Completion(
                text=json.dumps(
                    {
                        "selected": {
                            "title": "Add engine doc",
                            "rationale": "Clarify engine doc",
                            "repos": ["ocb"],
                            "task_keys": ["agentclaw/W1/D777"],
                            "scope_mode": "repo_scoped",
                            "instructions": "Add docs/engine.md",
                        }
                    }
                ),
                model="stub",
                cost_usd=0.01,
            )

    async def handle(role, prompt, workdir, read_only, max_turns):
        if role == "judge":
            return SubagentResult(
                role="judge", exit_status=ExitStatus.COMPLETED, text="Need engine doc"
            )
        if role == "optimizer":
            (workdir / "docs/engine.md").write_text("# Engine\n", encoding="utf-8")
            return SubagentResult(
                role="optimizer", exit_status=ExitStatus.COMPLETED, text="Wrote doc"
            )
        return SubagentResult(
            role="reviewer",
            exit_status=ExitStatus.COMPLETED,
            text=json.dumps({"approved": True, "notes": "clean"}),
        )

    asyncio.run(
        execute_mounted(
            {
                "io_mode": "mount_v1",
                "profile": "aicoding-rsi@1",
                "stage": "strategy",
                "run_id": "run_r2",
                "attempt": 1,
                "ref": "examples/aicoding-rsi@1.0.0",
                "paths": {
                    "shared_dir": str(shared),
                    "run_input_dir": str(r2_in),
                    "work_dir": str(tmp_path / "r2_work"),
                    "output_dir": str(r2_out),
                },
                "frozen": {
                    "archive_sha": sha,
                    "repos": {"ocb": {"sha": sha, "bundle": f"repos/ocb/{sha}.bundle"}},
                },
                "mutation_scope": {
                    "repo_allowlist": ["ocb:docs/**"],
                    "repo_pins": ["*:.github/**"],
                },
                "params": {},
            },
            manifest_path=_AICODING_STRATEGY_DIR / "strategy.json",
            models=_Models(),
            subagents=LocalSubagentRunner(handle),
        )
    )
    strat = coord.settle_strategy_output(
        scope=scope_id,
        run_id="run_r2",
        output_dir=r2_out,
        expected_ref="examples/aicoding-rsi@1.0.0",
        frozen_repo_shas={"ocb": sha},
        repo_scope=RepoMutationScope(
            allowlist=("ocb:docs/**",), pins=("*:.github/**",)
        ),
        requested_mode=BenchmarkMode.AFTER_ONLY,
        current_conditions_sha256=_COND,
    )
    assert strat.tasks_merged == 1
    assert (
        strat.next_mode is not None and strat.next_mode.mode is BenchmarkMode.AFTER_ONLY
    )

    # Evaluate candidate in after_only mode
    ev2_in, ev2_out = tmp_path / "ev2_in", tmp_path / "ev2_out"
    ev2_in.mkdir()
    (ev2_in / "evaluation_override.json").write_text(
        json.dumps(
            {
                "schema_version": "teamclaw.rsi-comparison/v1",
                "comparison_mode": "after_only",
                "comparison_id": "cmp-r2",
                "conditions_sha256": _COND,
                "baseline_id": "rsi-baseline-r1",
                "comparable": True,
                "scope_mode": "repo_scoped",
                "scheduled": 50,
                "scored": 50,
                "unknown_count": 0,
                "policy_violations": 0,
                "in_scope_regression_count": 0,
                "in_scope_resolved_delta": 3,
            }
        )
    )
    asyncio.run(
        execute_mounted(
            {
                "io_mode": "mount_v1",
                "profile": "aicoding-rsi@1",
                "stage": "evaluate",
                "run_id": "run_r2",
                "attempt": 1,
                "ref": "examples/aicoding-benchmark@1.0.0",
                "paths": {
                    "shared_dir": str(shared),
                    "run_input_dir": str(ev2_in),
                    "work_dir": str(tmp_path / "ev2_work"),
                    "output_dir": str(ev2_out),
                },
                "params": {"benchmark_mode": "after_only"},
            },
            manifest_path=_AICODING_EVAL_DIR / "evaluator.json",
        )
    )
    ev_settle = coord.settle_evaluation_output(
        scope=scope_id,
        run_id="run_r2",
        output_dir=ev2_out,
        expected_ref="examples/aicoding-benchmark@1.0.0",
        ceiling=PromotionCeiling.LOW_RISK_AUTO_PR,
        repo_patches=strat.repo_patches,
        target_revision=sha,
        target_meta={"repos": {"ocb": sha}},
    )
    assert ev_settle.gate is not None and ev_settle.gate.verdict is GateVerdict.PASS
    assert (
        ev_settle.promotion is not None
        and ev_settle.promotion.action is PromotionAction.AUTO_PR_AND_MERGE
    )

    # Host-side delivery verifies & applies patch cleanly on a fresh branch
    new_commit, delivered_dir = verify_and_apply_repo_patch(
        bundle,
        strat.repo_patches[0],
        branch_name="rsi/run_r2",
        commit_message="docs(rsi): add engine doc",
        dest_dir=tmp_path / "delivered_ocb",
    )
    assert (
        len(new_commit) == 40
        and (delivered_dir / "docs/engine.md").read_text() == "# Engine\n"
    )

    # Roll active baseline after merge -> old baseline retired, new baseline active!
    rolled = coord.roll_active_baseline_after_merge(
        scope=scope_id,
        run_id="run_r2",
        baseline_id="rsi-baseline-r2",
        conditions_sha256=_COND,
        target_revision=new_commit,
        target_meta={"repos": {"ocb": new_commit}},
        bundle_sha256=strat.repo_patches[0].bundle_sha256,
        knowledge_overlay_sha256=None,
        scheduled=50,
        scored=50,
        resolved=43,
        unknown=0,
        artifact_uri="runs/run_r2/eval/comparison.json",
    )
    assert rolled.status == "active"
    assert base_repo.get_active(scope_id) == rolled
    assert base_repo.get(scope_id, "rsi-baseline-r1").status == "retired"  # type: ignore[union-attr]


def test_tier1_strategy_bundle_registration_and_resolve_pair() -> None:
    from avernet_evolution import evaluation_release, strategy_release
    from avernet_evolution.core.evolution_strategy.image_manifest import (
        StrategyImageManifest,
    )
    from avernet_evolution.evaluation_release import EvaluationImageManifest

    from agentclaw.community.core.evolution_catalog.service import (
        EvolutionCatalogService,
    )

    class _MemReleaseRepo:
        def __init__(self) -> None:
            self.rows: dict[tuple[str, str, str, str], dict] = {}

        def insert(self, env: str, tenant: str, verified: dict) -> bool:
            rec = verified["registration"]
            key = (env, tenant, verified["kind"], f"{rec['id']}@{rec['version']}")
            self.rows[key] = rec
            return True

        def registrations(self, env: str, tenant: str, kind: str) -> list[dict]:
            return [
                v
                for (e, t, k, _), v in self.rows.items()
                if (e, t, k) == (env, tenant, kind)
            ]

        def lookup(
            self, env: str, tenant: str, kind: str, plugin_id: str, version: str
        ) -> dict | None:
            return self.rows.get((env, tenant, kind, f"{plugin_id}@{version}"))

    repo = _MemReleaseRepo()
    svc = EvolutionCatalogService(repo)  # type: ignore[arg-type]

    base_img = "registry.test/rsi/base@sha256:" + "a" * 64
    eval_img = "registry.test/rsi/eval@sha256:" + "b" * 64
    bundle_sha = "sha256:" + "c" * 64
    bundle_uri = (
        "oss://test-bucket/rsi/plugins/strategy/examples/aicoding-rsi/1.0.0/" + "c" * 64
    )
    commit = "d" * 40

    strat_manifest = StrategyImageManifest.model_validate_json(
        (_AICODING_STRATEGY_DIR / "strategy.json").read_bytes()
    )
    strat_desc = strategy_release.descriptor(
        strat_manifest,
        base_img,
        commit,
        bundle_uri=bundle_uri,
        bundle_sha256=bundle_sha,
    )
    eval_manifest = EvaluationImageManifest.model_validate_json(
        (_AICODING_EVAL_DIR / "evaluator.json").read_bytes()
    )
    eval_desc = evaluation_release.descriptor(eval_manifest, eval_img, commit)

    assert svc.register("t1", "examples", "registry.test/rsi", "strategy", strat_desc)
    assert svc.register("t1", "examples", "registry.test/rsi", "evaluator", eval_desc)

    pair = svc.resolve_pair(
        "t1", "examples/aicoding-rsi@1.0.0", "examples/aicoding-benchmark@1.0.0"
    )
    assert pair.strategy.image == base_img
    assert pair.strategy.bundle_uri == bundle_uri
    assert pair.strategy.bundle_sha256 == bundle_sha
    assert pair.evaluator.image == eval_img
    assert pair.evaluator.bundle_uri is None
    assert pair.evaluator.bundle_sha256 is None
