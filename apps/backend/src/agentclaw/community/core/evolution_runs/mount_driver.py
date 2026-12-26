"""Async ``mount_v1`` run driver: host OSS staging, ARCA start/poll/destroy, and Poolab eval queue."""

from __future__ import annotations

import json
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
    ExperienceExporterProtocol,
)
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    EvaluationSettlement,
    MountRunCoordinator,
    StrategySettlement,
)
from avernet_evolution.core.evolution_strategy.models import (
    RepoMutationScope,
    RepoPatch,
)
from avernet_evolution.core.evolution_verify.rsi_gate import (
    BenchmarkMode,
    PromotionAction,
    PromotionCeiling,
)

MountPhase = Literal[
    "pending",
    "snapshot_pending",
    "snapshot_ready",
    "strategy_running",
    "eval_queued",
    "await_human_pr_approval",
    "completed",
    "failed",
]


@runtime_checkable
class ObjectStoreBridgeProtocol(Protocol):
    """Host-side object storage bridge; credentials stay on the host, never in sandboxes."""

    def read_bytes(self, rel_path: str) -> bytes | None: ...

    def write_bytes(self, rel_path: str, data: bytes) -> None: ...

    def download_prefix(self, remote_prefix: str, local_dir: Path) -> list[str]: ...

    def upload_dir(self, local_dir: Path, remote_prefix: str) -> list[str]: ...


@runtime_checkable
class AsyncSandboxRunnerProtocol(Protocol):
    """Structural protocol satisfied by ``avernet_evolution.plugins.arca_agent.Arca``."""

    def start(self, claim: dict[str, Any]) -> dict[str, Any]: ...

    def poll(self, sid: str, ownership: dict[str, str]) -> dict[str, Any]: ...

    def collect_and_destroy(
        self, sid: str, ownership: dict[str, str]
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class MountRunSpec:
    """Immutable frozen configuration for one ``mount_v1`` run."""

    scope: str
    run_id: str
    profile: str
    strategy_ref: str
    strategy_image: str
    evaluator_ref: str
    oss_mount_id: str
    shared_remote_dir: str = "/rsi/shared"
    shared_local_dir: str = "/mnt/rsi/shared"
    runs_remote_root: str = "/rsi/runs"
    plugin_remote_dir: str | None = None
    plugin_sha256: str | None = None
    repo_allowlist: tuple[str, ...] = ()
    repo_pins: tuple[str, ...] = ()
    params: dict[str, Any] = field(default_factory=dict)
    requested_mode: BenchmarkMode | None = BenchmarkMode.AFTER_ONLY
    conditions_sha256: str = ""
    ceiling: PromotionCeiling = PromotionCeiling.NONE
    allowed_outbound_domains: tuple[str, ...] = ()
    outbound_operation_rule: dict[str, Any] | None = None
    runtime_overlay_rel_dir: str | None = None
    runtime_overlay_sha256: str | None = None
    env_vars: dict[str, str] = field(default_factory=dict)
    bot_experience: BotExperienceSnapshotSpec | None = None
    max_wall_clock_s: int = 3600
    eval_timeout_s: int = 21600
    attempt: int = 1
    auto_bootstrap: bool = True
    paired_bot_eval: bool = False
    pinned_snapshot: bool = False
    baseline: dict[str, Any] | None = None
    archive_inputs: dict[str, str] = field(default_factory=dict)

    repo_sources: dict[str, str] = field(default_factory=dict)

    def pinned_repo(self, name: str, sha: str) -> dict[str, str]:
        folder = f"targets/{self.repo_sources[name]}" if self.repo_sources else name
        return {"sha": sha, "bundle": f"repos/{folder}/{sha}.bundle"}

    def run_remote_dir(self) -> str:
        return f"{self.runs_remote_root.rstrip('/')}/{self.run_id}"

    def run_oss_prefix(self) -> str:
        return self.run_remote_dir().lstrip("/")


@dataclass(frozen=True)
class MountRunState:
    """JSON-serializable checkpoint persisted across host restarts."""

    run_id: str
    phase: MountPhase
    deadline_ts: float
    frozen_repos: dict[str, dict[str, str]] = field(default_factory=dict)
    sandbox_id: str | None = None
    ownership: dict[str, str] = field(default_factory=dict)
    eval_deadline_ts: float | None = None
    benchmark_mode: str | None = None
    request_sha256: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "phase": self.phase,
            "deadline_ts": self.deadline_ts,
            "frozen_repos": self.frozen_repos,
            "sandbox_id": self.sandbox_id,
            "ownership": self.ownership,
            "eval_deadline_ts": self.eval_deadline_ts,
            "benchmark_mode": self.benchmark_mode,
            "request_sha256": self.request_sha256,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MountRunState:
        return cls(
            run_id=str(data["run_id"]),
            phase=data["phase"],
            deadline_ts=float(data["deadline_ts"]),
            frozen_repos=dict(data.get("frozen_repos") or {}),
            sandbox_id=data.get("sandbox_id"),
            ownership=dict(data.get("ownership") or {}),
            eval_deadline_ts=(
                float(data["eval_deadline_ts"])
                if data.get("eval_deadline_ts") is not None
                else None
            ),
            benchmark_mode=data.get("benchmark_mode"),
            request_sha256=data.get("request_sha256"),
            error=data.get("error"),
        )


def _mount_dict(
    mount_id: str, remote_dir: str, local_dir: str, permission: str
) -> dict[str, str]:
    return {
        "id": mount_id,
        "remote_dir": remote_dir,
        "local_dir": local_dir,
        "permission": permission,
    }


class MountRunDriver:
    """Drives async ``mount_v1`` runs: OSS staging, ARCA lifecycle, and Poolab eval queue."""

    def __init__(
        self,
        *,
        coordinator: MountRunCoordinator,
        store: ObjectStoreBridgeProtocol,
        sandbox: AsyncSandboxRunnerProtocol,
        experience_exporter: ExperienceExporterProtocol | None = None,
    ) -> None:
        self._coordinator = coordinator
        self._store = store
        self._sandbox = sandbox
        self._experience_exporter = experience_exporter

    def _freeze_repos(self, spec: MountRunSpec) -> dict[str, dict[str, str]]:
        latest_rel = f"{spec.shared_remote_dir.strip('/')}/repos/latest.json"
        raw = None if spec.pinned_snapshot else self._store.read_bytes(latest_rel)
        frozen: dict[str, dict[str, str]] = {}
        if raw is not None:
            data = json.loads(raw.decode("utf-8"))
            for repo_name, entry in data.items():
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("sha"), str)
                    and isinstance(entry.get("bundle"), str)
                ):
                    bundle_rel = entry["bundle"].lstrip("/")
                    if not bundle_rel.startswith("repos/"):
                        bundle_rel = f"repos/{bundle_rel}"
                    frozen[str(repo_name)] = {"sha": entry["sha"], "bundle": bundle_rel}
        for pin in spec.repo_pins:
            repo_name, sep, sha = str(pin).partition("=")
            repo_name, sha = repo_name.strip(), sha.strip()
            if sep and repo_name and sha:
                frozen[repo_name] = spec.pinned_repo(repo_name, sha)
        if spec.repo_sources and set(frozen) != set(spec.repo_sources):
            raise ValueError("target_changed")
        return frozen

    def _export_experience(self, spec, input_dir):
        if self._experience_exporter is None:
            raise ValueError(
                "bot_experience requires MountRunDriver.experience_exporter"
            )
        self._experience_exporter.export_to_input_dir(spec.bot_experience, input_dir)

    def start_strategy(
        self,
        spec: MountRunSpec,
        *,
        now: float | None = None,
        prior_evaluation: dict[str, Any] | None = None,
    ) -> MountRunState:
        """Stage incremental input to OSS, launch ARCA mount sandbox, and return checkpoint state."""

        ts = time.time() if now is None else now
        deadline_ts = ts + spec.max_wall_clock_s
        frozen_repos = {} if spec.paired_bot_eval else self._freeze_repos(spec)
        run_remote = spec.run_remote_dir()
        run_prefix = spec.run_oss_prefix()

        with tempfile.TemporaryDirectory(prefix=f"rsi-in-{spec.run_id}-") as tmp:
            input_dir = Path(tmp) / "input"
            if spec.repo_sources:
                # Independent repositories never inherit the linked application's state.
                input_dir.mkdir()
                (input_dir / "repo-pins.json").write_text(
                    json.dumps({name: entry["sha"] for name, entry in frozen_repos.items()}, sort_keys=True),
                    encoding="utf-8",
                )
            else:
                self._coordinator.prepare_strategy_input(spec.scope, input_dir)
            if prior_evaluation is not None and not spec.repo_sources:
                eval_state = input_dir / "state/evaluations/latest.json"
                eval_state.parent.mkdir(parents=True, exist_ok=True)
                eval_state.write_text(
                    json.dumps(
                        prior_evaluation,
                        ensure_ascii=False,
                        sort_keys=True,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            if spec.bot_experience is not None:
                self._export_experience(spec, input_dir)
            self._store.upload_dir(input_dir, f"{run_prefix}/input")

        paths: dict[str, str] = {
            "shared_dir": spec.shared_local_dir,
            "run_input_dir": "/mnt/rsi/input",
            "work_dir": "/tmp/rsi-work",
            "output_dir": "/mnt/rsi/output",
        }
        mounts = [
            _mount_dict(
                spec.oss_mount_id,
                spec.shared_remote_dir,
                spec.shared_local_dir,
                "ro",
            ),
            _mount_dict(
                spec.oss_mount_id,
                f"{run_remote}/input",
                "/mnt/rsi/input",
                "ro",
            ),
            _mount_dict(
                spec.oss_mount_id,
                f"{run_remote}/output",
                "/mnt/rsi/output",
                "rw",
            ),
        ]
        job: dict[str, Any] = {
            "io_mode": "mount_v1",
            "profile": spec.profile,
            "stage": "strategy",
            "run_id": spec.run_id,
            "attempt": spec.attempt,
            "ref": spec.strategy_ref,
            "paths": paths,
            "frozen": {"repos": frozen_repos, **spec.archive_inputs},
            "mutation_scope": {
                **({"independent": True} if spec.repo_sources else {}),
                "repo_allowlist": list(spec.repo_allowlist),
                "repo_pins": list(spec.repo_pins),
            },
            "params": dict(spec.params),
            "max_wall_clock_s": spec.max_wall_clock_s,
        }
        if spec.plugin_remote_dir is not None:
            if not spec.plugin_sha256:
                raise ValueError(
                    "plugin_sha256 is required when plugin_remote_dir is set"
                )
            paths["plugin_dir"] = "/mnt/rsi/plugin"
            job["plugin_sha256"] = spec.plugin_sha256
            mounts.append(
                _mount_dict(
                    spec.oss_mount_id,
                    spec.plugin_remote_dir,
                    "/mnt/rsi/plugin",
                    "ro",
                )
            )

        claim: dict[str, Any] = {
            "run": spec.run_id,
            "image": spec.strategy_image,
            "deadline": deadline_ts,
            "mounts": mounts,
            "allowed_outbound_domains": list(spec.allowed_outbound_domains),
            "env_vars": dict(spec.env_vars),
            "job": job,
        }
        if spec.outbound_operation_rule is not None:
            claim["outbound_operation_rule"] = spec.outbound_operation_rule
        if spec.runtime_overlay_rel_dir is not None:
            rel_dir = spec.runtime_overlay_rel_dir.strip()
            if (
                not rel_dir
                or rel_dir.startswith("/")
                or "\\" in rel_dir
                or ".." in rel_dir.split("/")
            ):
                raise ValueError(
                    f"invalid runtime_overlay_rel_dir: {spec.runtime_overlay_rel_dir!r}"
                )
            if not spec.runtime_overlay_sha256:
                raise ValueError(
                    "runtime_overlay_sha256 is required when runtime_overlay_rel_dir is set"
                )
            claim["runtime_overlay"] = {
                "dir": f"{spec.shared_local_dir.rstrip('/')}/{rel_dir.lstrip('/')}",
                "sha256": spec.runtime_overlay_sha256,
            }
        started = self._sandbox.start(claim)
        return MountRunState(
            run_id=spec.run_id,
            phase="strategy_running",
            deadline_ts=deadline_ts,
            frozen_repos=frozen_repos,
            sandbox_id=str(started["sandbox"]),
            ownership=dict(started["ownership"]),
        )

    def poll_strategy(
        self,
        state: MountRunState,
        spec: MountRunSpec,
        *,
        now: float | None = None,
    ) -> tuple[MountRunState, StrategySettlement | None]:
        """Poll running strategy sandbox; destroy sandbox before reading and settling outputs."""

        if state.phase != "strategy_running" or not state.sandbox_id:
            raise ValueError(f"cannot poll_strategy in phase {state.phase!r}")
        ts = time.time() if now is None else now
        run_prefix = spec.run_oss_prefix()

        if ts >= state.deadline_ts:
            self._sandbox.collect_and_destroy(state.sandbox_id, state.ownership)
            return (
                MountRunState(
                    run_id=state.run_id,
                    phase="failed",
                    deadline_ts=state.deadline_ts,
                    frozen_repos=state.frozen_repos,
                    error="strategy_deadline_exceeded",
                ),
                None,
            )

        status_raw = self._store.read_bytes(f"{run_prefix}/output/status.json")
        step_status = (
            json.loads(status_raw.decode("utf-8")).get("status")
            if status_raw is not None
            else None
        )
        sb_info = self._sandbox.poll(state.sandbox_id, state.ownership)
        if (
            step_status not in {"completed", "failed"}
            and sb_info.get("status") == "RUNNING"
        ):
            return state, None

        # Always confirm sandbox DESTROYED before Backend trusts any output files.
        self._sandbox.collect_and_destroy(state.sandbox_id, state.ownership)
        if step_status == "failed":
            detail = (
                json.loads(status_raw.decode("utf-8")).get("detail")
                if status_raw
                else "strategy step failed"
            )
            return (
                MountRunState(
                    run_id=state.run_id,
                    phase="failed",
                    deadline_ts=state.deadline_ts,
                    frozen_repos=state.frozen_repos,
                    error=str(detail),
                ),
                None,
            )

        with tempfile.TemporaryDirectory(prefix=f"rsi-out-{spec.run_id}-") as tmp:
            out_dir = Path(tmp) / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            self._store.download_prefix(f"{run_prefix}/output", out_dir)
            repo_scope = RepoMutationScope(
                independent=bool(spec.repo_sources),
                allowlist=spec.repo_allowlist,
                pins=spec.repo_pins,
            )
            frozen_shas = {k: v["sha"] for k, v in state.frozen_repos.items()}
            settlement = self._coordinator.settle_strategy_output(
                scope=spec.scope,
                run_id=spec.run_id,
                output_dir=out_dir,
                expected_ref=spec.strategy_ref,
                frozen_repo_shas=frozen_shas,
                repo_scope=repo_scope,
                requested_mode=(
                    None if spec.params.get("analysis_only") else spec.requested_mode
                ),
                current_conditions_sha256=spec.conditions_sha256,
                artifact_prefix=f"{run_prefix}/output/artifacts",
                auto_bootstrap=spec.auto_bootstrap,
            )

        if spec.paired_bot_eval and settlement.candidate and not spec.params.get("analysis_only"):
            if (
                not spec.bot_experience
                or settlement.candidate.get("kind") != "genome"
                or settlement.repo_patches
                or not settlement.candidate.get("patch_sha256")
            ):
                raise ValueError("paired Bot evaluation requires one verified Genome candidate")
            # The host evaluates the candidate. Never enqueue it for the Poolab worker.
            return (
                MountRunState(
                    run_id=state.run_id,
                    phase="eval_queued",
                    deadline_ts=state.deadline_ts,
                    benchmark_mode=BenchmarkMode.PAIRED.value,
                    eval_deadline_ts=ts + spec.eval_timeout_s,
                ),
                settlement,
            )

        if settlement.next_mode is None or spec.params.get("analysis_only"):
            return (
                MountRunState(
                    run_id=state.run_id,
                    phase="completed",
                    deadline_ts=state.deadline_ts,
                    frozen_repos=state.frozen_repos,
                ),
                settlement,
            )

        # Queue evaluation request on OSS for the dedicated Poolab worker to pull.
        eval_request = {
            "io_mode": "mount_v1",
            "run_id": spec.run_id,
            "attempt": spec.attempt,
            "evaluator_ref": spec.evaluator_ref,
            "benchmark_mode": settlement.next_mode.mode.value,
            "conditions_sha256": spec.conditions_sha256,
            "frozen_repos": state.frozen_repos,
            "repo_patches": [rp.to_json() for rp in settlement.repo_patches],
            "output_prefix": f"{run_prefix}/eval/output",
            "strategy_output_prefix": f"{run_prefix}/output",
        }
        if spec.baseline:
            eval_request["baseline"] = spec.baseline
        self._store.write_bytes(
            f"{run_prefix}/eval/request.json",
            (
                json.dumps(eval_request, ensure_ascii=False, sort_keys=True, indent=2)
                + "\n"
            ).encode("utf-8"),
        )
        return (
            MountRunState(
                run_id=state.run_id,
                phase="eval_queued",
                deadline_ts=state.deadline_ts,
                frozen_repos=state.frozen_repos,
                eval_deadline_ts=ts + spec.eval_timeout_s,
                benchmark_mode=settlement.next_mode.mode.value,
            ),
            settlement,
        )

    def poll_evaluation(
        self,
        state: MountRunState,
        spec: MountRunSpec,
        repo_patches: tuple[RepoPatch, ...],
        *,
        now: float | None = None,
    ) -> tuple[MountRunState, EvaluationSettlement | None]:
        """Poll OSS for Poolab evaluation outputs and settle gate or baseline."""

        if state.phase != "eval_queued":
            raise ValueError(f"cannot poll_evaluation in phase {state.phase!r}")
        ts = time.time() if now is None else now
        run_prefix = spec.run_oss_prefix()

        result_raw = self._store.read_bytes(f"{run_prefix}/eval/output/result.json")
        if result_raw is None:
            if state.eval_deadline_ts is not None and ts >= state.eval_deadline_ts:
                return (
                    MountRunState(
                        run_id=state.run_id,
                        phase="failed",
                        deadline_ts=state.deadline_ts,
                        frozen_repos=state.frozen_repos,
                        benchmark_mode=state.benchmark_mode,
                        error="eval_deadline_exceeded",
                    ),
                    None,
                )
            return state, None

        with tempfile.TemporaryDirectory(prefix=f"rsi-eval-{spec.run_id}-") as tmp:
            eval_dir = Path(tmp) / "eval_output"
            eval_dir.mkdir(parents=True, exist_ok=True)
            self._store.download_prefix(f"{run_prefix}/eval/output", eval_dir)
            if state.request_sha256 or spec.baseline:
                marker = json.loads((eval_dir / "result.json").read_bytes())
                if (
                    marker.get("evaluation_kind") != "comparison"
                    or marker.get("report_file") != "evaluation/comparison.json"
                ):
                    raise ValueError("expected a paired comparison")
                if state.request_sha256 and (
                    type(marker.get("attempt", 1)) is not int
                    or marker.get("attempt", 1) != spec.attempt
                    or marker.get("request_sha256", state.request_sha256)
                    != state.request_sha256
                ):
                    raise ValueError("invalid_evaluation_receipt")
            if spec.baseline:
                report = json.loads(
                    (eval_dir / "evaluation/comparison.json").read_bytes()
                )
                if (
                    report.get("baseline_id") != spec.baseline["baseline_id"]
                    or report.get("conditions_sha256") != spec.conditions_sha256
                    or report.get("comparison_mode") != "paired"
                    or {k: v["sha"] for k, v in state.frozen_repos.items()}
                    != spec.baseline["pins"]
                ):
                    raise ValueError("baseline_identity_mismatch")
            if spec.paired_bot_eval:
                marker = json.loads((eval_dir / "result.json").read_bytes())
                if marker.get("evaluation_kind") != "comparison":
                    raise ValueError("Bot evaluation cannot register a baseline")
            repo_shas = {
                k: v["sha"] for k, v in state.frozen_repos.items() if "sha" in v
            }
            settlement = self._coordinator.settle_evaluation_output(
                scope=spec.scope,
                run_id=spec.run_id,
                output_dir=eval_dir,
                expected_ref=spec.evaluator_ref,
                ceiling=spec.ceiling,
                repo_patches=repo_patches,
                target_revision=next(iter(repo_shas.values()), None),
                target_meta={"repos": repo_shas} if repo_shas else None,
                artifact_prefix=f"{run_prefix}/eval/output",
            )

        next_phase: MountPhase = "completed"
        if (
            settlement.promotion is not None
            and settlement.promotion.action is PromotionAction.MANUAL_APPROVAL_REQUIRED
        ):
            next_phase = "await_human_pr_approval"
        return (
            MountRunState(
                run_id=state.run_id,
                phase=next_phase,
                deadline_ts=state.deadline_ts,
                frozen_repos=state.frozen_repos,
                benchmark_mode=state.benchmark_mode,
            ),
            settlement,
        )
