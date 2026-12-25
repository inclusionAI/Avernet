"""Coordinator for ``mount_v1`` runs: incremental index, three-mode Benchmark gate, and rolling baselines."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from avernet_evolution.core.evolution_strategy.models import (
    RepoMutationScope,
    RepoPatch,
)
from avernet_evolution.core.evolution_verify.rsi_gate import (
    BaselineSummary,
    BenchmarkMode,
    ComparisonReport,
    GateDecision,
    ModeDecision,
    PromotionCeiling,
    PromotionPlan,
    decide_benchmark_mode,
    decide_promotion_action,
    evaluate_conservative_gate,
)
from injector import inject

from agentclaw.community.core.evolution_runs.baseline_protocol import (
    BaselineRecord,
    EvolutionBaselineRepositoryProtocol,
)
from agentclaw.community.core.evolution_runs.mount_outputs import (
    verify_mounted_strategy_output,
)
from agentclaw.community.core.evolution_runs.task_index_protocol import (
    EvolutionTaskIndexRepositoryProtocol,
)


@dataclass(frozen=True)
class StrategySettlement:
    tasks_merged: int
    summary: dict[str, Any] | None
    candidate: dict[str, Any] | None
    repo_patches: tuple[RepoPatch, ...]
    next_mode: ModeDecision | None
    report_sha256: str | None = None


@dataclass(frozen=True)
class EvaluationSettlement:
    kind: str  # "baseline" | "comparison" | "candidate_only"
    baseline: BaselineRecord | None = None
    gate: GateDecision | None = None
    promotion: PromotionPlan | None = None
    comparison: ComparisonReport | None = None
    scores: list[dict] | None = None
    feedback: dict[str, str] | None = None
    final_cases: list[dict] | None = None
    receipt: dict[str, Any] | None = None


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _to_baseline_summary(record: BaselineRecord | None) -> BaselineSummary | None:
    if record is None:
        return None
    return BaselineSummary(
        baseline_id=record.baseline_id,
        status=record.status,  # type: ignore[arg-type]
        conditions_sha256=record.conditions_sha256,
        scheduled=record.scheduled,
        scored=record.scored,
        resolved=record.resolved,
        unknown=record.unknown,
        bundle_sha256=record.bundle_sha256,
        knowledge_overlay_sha256=record.knowledge_overlay_sha256,
    )


class MountRunCoordinator:
    """Coordinates ``mount_v1`` pre-flight export, output verification, gating, and baseline rolling."""

    @inject
    def __init__(
        self,
        task_index: EvolutionTaskIndexRepositoryProtocol,
        baselines: EvolutionBaselineRepositoryProtocol,
    ) -> None:
        self._task_index = task_index
        self._baselines = baselines

    def prepare_strategy_input(self, scope: str, run_input_dir: Path) -> Path:
        """Export current SQL incremental analysis index into ``run_input_dir/state/analyses/index.json``."""

        snapshot = self._task_index.export_analyses_index(scope)
        target = run_input_dir / "state/analyses/index.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        return target

    def settle_strategy_output(
        self,
        *,
        scope: str,
        run_id: str,
        output_dir: Path,
        expected_ref: str,
        frozen_repo_shas: dict[str, str],
        repo_scope: RepoMutationScope,
        requested_mode: BenchmarkMode | None,
        current_conditions_sha256: str,
        artifact_prefix: str = "",
        auto_bootstrap: bool = True,
    ) -> StrategySettlement:
        """Verify strategy outputs, persist incremental state, and decide evaluation mode."""

        verified = verify_mounted_strategy_output(
            output_dir,
            expected_run_id=run_id,
            expected_ref=expected_ref,
            frozen_repo_shas=frozen_repo_shas,
            repo_scope=repo_scope,
        )
        merged = 0
        if verified["state"] is not None:
            merged = self._task_index.merge_analyses_index(
                scope,
                run_id,
                verified["state"],
                artifact_prefix=artifact_prefix,
            )
        repo_patches = tuple(verified["repo_patches"])
        next_mode: ModeDecision | None = None
        # Strategy-only submissions must settle independently of any external
        # evaluator or active reference. A later fork selects its own profile.
        if requested_mode is not None and (
            repo_patches or requested_mode is BenchmarkMode.BASELINE_BOOTSTRAP
        ):
            active = _to_baseline_summary(self._baselines.get_active(scope))
            next_mode = decide_benchmark_mode(
                requested_mode,
                active,
                current_conditions_sha256,
                auto_bootstrap=auto_bootstrap,
            )
        return StrategySettlement(
            tasks_merged=merged,
            summary=verified["summary"],
            candidate=verified["candidate"],
            repo_patches=repo_patches,
            next_mode=next_mode,
            report_sha256=verified["result"]["files"].get("artifacts/report.md"),
        )

    def settle_evaluation_output(
        self,
        *,
        scope: str,
        run_id: str,
        output_dir: Path,
        expected_ref: str,
        ceiling: PromotionCeiling,
        repo_patches: tuple[RepoPatch, ...],
        target_revision: str | None = None,
        target_meta: dict[str, Any] | None = None,
        artifact_prefix: str = "",
    ) -> EvaluationSettlement:
        """Verify mounted evaluation receipt and apply conservative gate or register baseline."""

        root = output_dir.resolve()
        result_path = root / "result.json"
        if not result_path.is_file():
            raise ValueError("missing mount_v1 evaluation result.json")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if (
            result.get("io_mode") != "mount_v1"
            or result.get("stage") != "evaluate"
            or result.get("run_id") != run_id
            or result.get("ref") != expected_ref
            or result.get("status") != "completed"
        ):
            raise ValueError("evaluation result identity mismatch")

        report_rel = str(result.get("report_file") or "")
        files = result.get("files") or {}
        if report_rel not in files:
            raise ValueError("evaluation report_file missing from digest map")
        report_path = (root / report_rel).resolve()
        if not report_path.is_relative_to(root) or not report_path.is_file():
            raise ValueError("evaluation report file missing or escaped")
        raw_bytes = report_path.read_bytes()
        if _sha256_bytes(raw_bytes) != files[report_rel]:
            raise ValueError("evaluation report digest mismatch")

        kind = result.get("evaluation_kind")
        prefix = artifact_prefix.rstrip("/")
        artifact_uri = f"{prefix}/{report_rel}" if prefix else report_rel

        if kind == "baseline":
            summary = BaselineSummary.model_validate_json(raw_bytes)
            clean = (
                summary.unknown == 0
                and summary.scored == summary.scheduled
                and summary.scheduled > 0
            )
            status = "active" if clean else "provisional"
            reason = None if clean else f"incomplete or unknown={summary.unknown}"
            stored = self._baselines.record_baseline(
                BaselineRecord(
                    baseline_id=summary.baseline_id,
                    scope=scope,
                    status=status,
                    source_run_id=run_id,
                    conditions_sha256=summary.conditions_sha256,
                    target_revision=target_revision,
                    target_meta=target_meta,
                    bundle_sha256=summary.bundle_sha256,
                    knowledge_overlay_sha256=summary.knowledge_overlay_sha256,
                    scheduled=summary.scheduled,
                    scored=summary.scored,
                    resolved=summary.resolved,
                    unknown=summary.unknown,
                    baseline_artifact_uri=artifact_uri,
                    provisional_reason=reason,
                )
            )
            return EvaluationSettlement(kind="baseline", baseline=stored)

        if kind == "comparison":
            report = ComparisonReport.model_validate_json(raw_bytes)
            gate = evaluate_conservative_gate(report)
            promotion = decide_promotion_action(ceiling, gate, repo_patches)
            return EvaluationSettlement(
                kind="comparison",
                gate=gate,
                promotion=promotion,
                comparison=report,
                # Preserve the binding from the exact marker verified above.
                receipt={"request_sha256": result["request_sha256"]}
                if "request_sha256" in result
                else None,
            )

        raise ValueError(f"unsupported evaluation_kind: {kind!r}")

    def roll_active_baseline_after_merge(
        self,
        *,
        scope: str,
        run_id: str,
        baseline_id: str,
        conditions_sha256: str,
        target_revision: str | None,
        target_meta: dict[str, Any] | None,
        bundle_sha256: str | None,
        knowledge_overlay_sha256: str | None,
        scheduled: int,
        scored: int,
        resolved: int,
        unknown: int,
        artifact_uri: str,
    ) -> BaselineRecord:
        """Promote a clean post-merge winning candidate evaluation into the new active baseline."""

        return self._baselines.record_baseline(
            BaselineRecord(
                baseline_id=baseline_id,
                scope=scope,
                status="active",
                source_run_id=run_id,
                conditions_sha256=conditions_sha256,
                target_revision=target_revision,
                target_meta=target_meta,
                bundle_sha256=bundle_sha256,
                knowledge_overlay_sha256=knowledge_overlay_sha256,
                scheduled=scheduled,
                scored=scored,
                resolved=resolved,
                unknown=unknown,
                baseline_artifact_uri=artifact_uri,
            )
        )
