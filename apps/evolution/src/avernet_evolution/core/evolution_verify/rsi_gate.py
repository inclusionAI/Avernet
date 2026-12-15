"""Three-mode Benchmark gate (``teamclaw.rsi-comparison/v1``) and tiered promotion policy.

Pure, transport-free domain logic shared by the Backend coordinator and
evaluation plugins (no ``os`` or HTTP imports).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from avernet_evolution.core.evolution_strategy.models import RepoMutationScope, RepoPatch

ScopeMode = Literal["full", "repo_scoped"]


class BenchmarkMode(StrEnum):
    AFTER_ONLY = "after_only"
    BASELINE_BOOTSTRAP = "baseline_bootstrap"
    PAIRED = "paired"
    ANALYSIS_ONLY = "analysis_only"


class GateVerdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    NEEDS_PAIRED_CONFIRMATION = "NEEDS_PAIRED_CONFIRMATION"


class PromotionCeiling(StrEnum):
    NONE = "none"  # L0: manual Owner approval before PR creation
    LOW_RISK_AUTO_PR = "low_risk_auto_pr"  # L1: auto PR + auto-merge for docs-only clean PASS


class PromotionAction(StrEnum):
    DO_NOT_PROMOTE = "do_not_promote"
    MANUAL_APPROVAL_REQUIRED = "manual_approval_required"
    AUTO_PR_AND_MERGE = "auto_pr_and_merge"


class PairedConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    k: int = Field(strict=True, ge=2)
    instance_ids: list[str] = Field(min_length=1)
    before_passes: dict[str, int]
    after_passes: dict[str, int]
    batch_refs: list[str] = Field(default_factory=list)


class ComparisonReport(BaseModel):
    """Canonical ``teamclaw.rsi-comparison/v1`` evaluation result payload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["teamclaw.rsi-comparison/v1"] = "teamclaw.rsi-comparison/v1"
    comparison_mode: Literal["after_only", "paired"] = "after_only"
    comparison_id: str = Field(min_length=1)
    conditions_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_id: str | None = None
    comparable: bool
    scope_mode: ScopeMode = "full"
    scheduled: int = Field(strict=True, ge=1)
    scored: int = Field(strict=True, ge=0)
    unknown_count: int = Field(default=0, strict=True, ge=0)
    policy_violations: int = Field(default=0, strict=True, ge=0)
    in_scope_regression_count: int = Field(default=0, strict=True, ge=0)
    in_scope_resolved_delta: int = Field(default=0, strict=True)
    asset_touched_regressions: int = Field(default=0, strict=True, ge=0)
    control_domain_drop: int = Field(default=0, strict=True, ge=0)
    control_domain_total: int = Field(default=0, strict=True, ge=0)
    needs_paired_confirmation_ids: list[str] = Field(default_factory=list)
    paired_confirmation: PairedConfirmation | None = None


class BaselineSummary(BaseModel):
    """Minimal baseline metadata needed to decide execution mode and rolling eligibility."""

    model_config = ConfigDict(extra="forbid")

    baseline_id: str = Field(min_length=1)
    status: Literal["active", "provisional", "stale", "retired"]
    conditions_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    scheduled: int = Field(strict=True, ge=1)
    scored: int = Field(strict=True, ge=0)
    resolved: int = Field(strict=True, ge=0)
    unknown: int = Field(strict=True, ge=0)
    bundle_sha256: str | None = None
    knowledge_overlay_sha256: str | None = None


@dataclass(frozen=True)
class ModeDecision:
    mode: BenchmarkMode
    blocked_reason: str | None = None


@dataclass(frozen=True)
class GateDecision:
    verdict: GateVerdict
    reasons: tuple[str, ...]
    paired_confirmation_ids: tuple[str, ...] = ()
    used_stage2: bool = False


@dataclass(frozen=True)
class PromotionPlan:
    action: PromotionAction
    reasons: tuple[str, ...]
    auto_merge: bool = False


_LOW_RISK_DOC_SCOPE = RepoMutationScope(
    allowlist=(
        "*:AGENTS.md",
        "*:CONTEXT-MAP.md",
        "*:CONTEXT.md",
        "*:**/README.md",
        "*:docs/**",
    ),
    pins=("*:.github/**", "*:docs/arch/**", "*:autocoding/skills/**"),
)


def decide_benchmark_mode(
    requested: BenchmarkMode,
    active_baseline: BaselineSummary | None,
    current_conditions_sha256: str,
    *,
    auto_bootstrap: bool = True,
) -> ModeDecision:
    """Resolve the effective Benchmark mode before viewing any candidate score."""

    if requested in (BenchmarkMode.ANALYSIS_ONLY, BenchmarkMode.PAIRED, BenchmarkMode.BASELINE_BOOTSTRAP):
        return ModeDecision(mode=requested)
    if active_baseline is None or active_baseline.status != "active":
        if auto_bootstrap:
            return ModeDecision(mode=BenchmarkMode.BASELINE_BOOTSTRAP)
        return ModeDecision(mode=BenchmarkMode.AFTER_ONLY, blocked_reason="BLOCKED / NO_BASELINE")
    if (
        active_baseline.conditions_sha256 != current_conditions_sha256
        or active_baseline.unknown != 0
        or active_baseline.scored != active_baseline.scheduled
    ):
        if auto_bootstrap:
            return ModeDecision(mode=BenchmarkMode.BASELINE_BOOTSTRAP)
        return ModeDecision(mode=BenchmarkMode.AFTER_ONLY, blocked_reason="BLOCKED / BASELINE_STALE")
    return ModeDecision(mode=BenchmarkMode.AFTER_ONLY)


def evaluate_conservative_gate(report: ComparisonReport) -> GateDecision:
    """Apply the two-stage conservative regression gate to a ``ComparisonReport``."""

    if not report.comparable:
        return GateDecision(GateVerdict.BLOCKED, ("baseline and candidate are not comparable",))
    if report.scored != report.scheduled or report.unknown_count > 0:
        return GateDecision(
            GateVerdict.BLOCKED,
            (
                f"incomplete denominator: scored={report.scored}/{report.scheduled}, unknown={report.unknown_count}",
            ),
        )
    if report.comparison_mode == "after_only" and not report.baseline_id:
        return GateDecision(GateVerdict.BLOCKED, ("after_only comparison requires baseline_id",))

    fail_reasons: list[str] = []
    if report.policy_violations > 0:
        fail_reasons.append(f"policy_violations={report.policy_violations}")
    if report.asset_touched_regressions > 0:
        fail_reasons.append(f"causal asset_touched 1->0 regressions={report.asset_touched_regressions}")
    if report.in_scope_regression_count > 2 or report.in_scope_resolved_delta < -2:
        fail_reasons.append(
            f"in-scope regression exceeded bound: regressions={report.in_scope_regression_count}, "
            f"delta={report.in_scope_resolved_delta}"
        )
    if report.control_domain_drop > 3 or (
        report.control_domain_total > 0 and report.control_domain_drop / report.control_domain_total >= 0.2
    ):
        fail_reasons.append(
            f"control-domain drop exceeded bound: {report.control_domain_drop}/{report.control_domain_total}"
        )
    if fail_reasons:
        return GateDecision(GateVerdict.FAIL, tuple(fail_reasons))

    # Stage 2: <= 2 untouched In-Scope 1->0 regressions require symmetric k=2 paired confirmation.
    if report.in_scope_regression_count > 0:
        conf = report.paired_confirmation
        if conf is None:
            ids = tuple(report.needs_paired_confirmation_ids)
            if not ids:
                return GateDecision(
                    GateVerdict.FAIL,
                    ("in-scope regressions present without paired confirmation instance_ids",),
                )
            return GateDecision(
                GateVerdict.NEEDS_PAIRED_CONFIRMATION,
                (f"requires pre-fixed symmetric k=2 paired confirmation for {len(ids)} instance(s)",),
                paired_confirmation_ids=ids,
            )
        per_task_ok = all(
            conf.after_passes.get(iid, 0) >= conf.before_passes.get(iid, 0) for iid in conf.instance_ids
        )
        sum_ok = sum(conf.after_passes.get(iid, 0) for iid in conf.instance_ids) >= sum(
            conf.before_passes.get(iid, 0) for iid in conf.instance_ids
        )
        if not (per_task_ok and sum_ok):
            return GateDecision(
                GateVerdict.FAIL,
                ("stage-2 symmetric paired confirmation failed to recover in-scope regressions",),
                used_stage2=True,
            )
        return GateDecision(
            GateVerdict.PASS,
            ("sampling_variance_confirmed by symmetric paired re-evaluation",),
            used_stage2=True,
        )

    return GateDecision(GateVerdict.PASS, ("clean pass with zero in-scope regressions and zero unknown",))


def decide_promotion_action(
    ceiling: PromotionCeiling,
    gate: GateDecision,
    repo_patches: tuple[RepoPatch, ...],
) -> PromotionPlan:
    """Resolve L0/L1/L2 delivery behavior from binding ceiling, gate verdict, and touched paths."""

    if gate.verdict is not GateVerdict.PASS or not repo_patches:
        return PromotionPlan(
            PromotionAction.DO_NOT_PROMOTE,
            (f"gate={gate.verdict.value}; promotion blocked",),
            auto_merge=False,
        )
    if ceiling is PromotionCeiling.NONE:
        return PromotionPlan(
            PromotionAction.MANUAL_APPROVAL_REQUIRED,
            ("binding ceiling is L0 (manual owner approval required)",),
            auto_merge=False,
        )

    downgrade_reasons: list[str] = []
    if gate.used_stage2:
        downgrade_reasons.append("stage-2 paired confirmation was used (L2 manual review required)")
    if len({rp.repo for rp in repo_patches}) > 1:
        downgrade_reasons.append("cross-repository change requires L2 manual review")
    for rp in repo_patches:
        for path in rp.changed_paths:
            if not _LOW_RISK_DOC_SCOPE.permits(rp.repo, path):
                downgrade_reasons.append(f"path {rp.repo}:{path} outside L1 low-risk doc scope")

    if downgrade_reasons:
        return PromotionPlan(
            PromotionAction.MANUAL_APPROVAL_REQUIRED,
            tuple(downgrade_reasons),
            auto_merge=False,
        )
    return PromotionPlan(
        PromotionAction.AUTO_PR_AND_MERGE,
        ("L1 low-risk doc change passed clean benchmark gate; eligible for auto-PR with CI auto-merge",),
        auto_merge=True,
    )
