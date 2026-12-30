"""Mounted-directory sandbox runtime (``io_mode == 'mount_v1'``).

Reads large shared inputs from read-only mount directories, writes state,
artifacts, patches and integrity receipts to the attempt's exclusive writable
output directory, and emits only a compact receipt on stdout.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from avernet_evolution.core.evolution_strategy import (
    Budget,
    LocalArtifacts,
    LocalRepoFactory,
    LocalStateStore,
    LocalTaskArchive,
    RepoMutationScope,
    RunSummary,
    build_context,
    candidate_id_of,
    load_parent_genome,
)
from avernet_evolution.core.evolution_strategy.feedback import mounted_feedback
from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.core.evolution_strategy.params_schema import validate as validate_params
from avernet_evolution.evaluation_release import EvaluationImageManifest

from .dataset import verify_dataset
from .entrypoint import image_strategy
from .mount_llm import open_mount_llm_from_env
from .plugin_bundle import load_mounted_strategy


class MountPaths(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shared_dir: str = Field(min_length=1)
    run_input_dir: str = Field(min_length=1)
    work_dir: str = Field(min_length=1)
    output_dir: str = Field(min_length=1)
    plugin_dir: str | None = Field(default=None, min_length=1)


class MountRepoSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    bundle: str = Field(min_length=1)


class MountFrozenInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_genome_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    candidate_diffs_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    feedback_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    archive_sha: str | None = None
    archive_rel_path: str = "aicoding"
    repos: dict[str, MountRepoSpec] = Field(default_factory=dict)


class MountMutationScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    independent: bool = False
    repo_allowlist: list[str] = Field(default_factory=list)
    repo_pins: list[str] = Field(default_factory=list)


class MountJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    io_mode: Literal["mount_v1"]
    profile: str = Field(min_length=1, max_length=128)
    stage: Literal["strategy", "evaluate"]
    run_id: str = Field(min_length=1, max_length=128)
    attempt: int = Field(default=1, strict=True, ge=1)
    ref: str = Field(min_length=1, max_length=260)
    revision: str = Field(default="sha256:" + "0" * 64, pattern=r"^sha256:[0-9a-f]{64}$")
    paths: MountPaths
    plugin_sha256: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    frozen: MountFrozenInputs = Field(default_factory=MountFrozenInputs)
    mutation_scope: MountMutationScope = Field(default_factory=MountMutationScope)
    params: dict[str, Any] = Field(default_factory=dict)
    max_usd: float = Field(default=100.0, ge=0.0)
    max_wall_clock_s: int = Field(default=3600, strict=True, ge=1)

    @model_validator(mode="after")
    def _validate_plugin_mount(self) -> MountJob:
        if self.paths.plugin_dir is not None and self.plugin_sha256 is None:
            raise ValueError("paths.plugin_dir requires plugin_sha256 for fail-closed verification")
        if self.plugin_sha256 is not None and self.paths.plugin_dir is None:
            raise ValueError("plugin_sha256 requires paths.plugin_dir")
        return self


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> str:
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode(
        "utf-8"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _write_status(output_dir: Path, *, status: str, job: MountJob, detail: str | None = None) -> None:
    payload: dict[str, Any] = {
        "status": status,
        "run_id": job.run_id,
        "stage": job.stage,
        "attempt": job.attempt,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if detail is not None:
        payload["detail"] = detail
    _write_json(output_dir / "status.json", payload)


async def execute_mounted(
    raw_job: dict[str, Any],
    *,
    manifest_path: Path | None = None,
    models: Any | None = None,
    subagents: Any | None = None,
) -> dict[str, Any]:
    """Execute one ``mount_v1`` strategy or evaluate step and persist outputs to ``output_dir``."""

    started = time.monotonic()
    job = MountJob.model_validate(raw_job)
    shared_dir = Path(job.paths.shared_dir).resolve()
    run_input_dir = Path(job.paths.run_input_dir).resolve()
    work_dir = Path(job.paths.work_dir).resolve()
    output_dir = Path(job.paths.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    _write_status(output_dir, status="running", job=job)
    if job.stage == "evaluate":
        return await _execute_mounted_evaluate(
            job,
            shared_dir=shared_dir,
            run_input_dir=run_input_dir,
            work_dir=work_dir,
            output_dir=output_dir,
            manifest_path=manifest_path,
        )
    try:
        if job.paths.plugin_dir is not None:
            assert job.plugin_sha256 is not None
            manifest, strategy_factory = load_mounted_strategy(
                Path(job.paths.plugin_dir),
                job.plugin_sha256,
                job.ref,
            )
        else:
            mpath = manifest_path or Path(os.environ["EVOLUTION_STRATEGY_MANIFEST"])
            manifest = StrategyImageManifest.model_validate_json(mpath.read_bytes())
            if manifest.ref != job.ref:
                raise ValueError("mismatched strategy manifest ref")
            strategy_factory = image_strategy(manifest)[manifest.ref]
        if manifest.params_schema is not None:
            problems = validate_params(job.params, manifest.params_schema)
            if problems:
                raise ValueError("invalid strategy params: " + "; ".join(problems))

        use_host = job.params.get("agent_backend") == "host"
        llm_client = None
        if not use_host and (models is None or subagents is None):
            llm_client = open_mount_llm_from_env()
        resolved_models = models if models is not None else llm_client
        # SDK 1 treated a supplied provider as a model grant even when needs
        # omitted it. Resolve this before the separate, manifest-gated host relay.
        grants = set(manifest.needs) | {"candidates@1"}
        if manifest.sdk == 1 and resolved_models is not None:
            grants.add("models@1")
        resolved_subagents = subagents if subagents is not None else llm_client
        model_pin = run_input_dir / "strategy-model.json"
        if use_host and "models@1" in manifest.needs and models is None and model_pin.is_file():
            from .mount_models import MountedModels

            if not job.paths.plugin_dir:
                raise ValueError("host models require a pinned plugin")
            pin = json.loads(model_pin.read_bytes())
            resolved_models = MountedModels(output_dir, pin["model"], started + job.max_wall_clock_s - 15)

        repo_scope = (
            RepoMutationScope(
                independent=job.mutation_scope.independent,
                allowlist=tuple(job.mutation_scope.repo_allowlist),
                pins=tuple(job.mutation_scope.repo_pins),
            )
            if job.mutation_scope.repo_allowlist
            else None
        )
        from avernet_evolution.core.evolution_strategy.storage import RunStorage

        storage = RunStorage(
            input_dir=run_input_dir / "storage",
            output_dir=output_dir / "storage",
            granted="storage@1" in manifest.needs,
        )
        if (
            use_host
            and "agents.isolated@1" not in manifest.needs
            and (
                set(manifest.needs) & {"dataset.files@1", "evaluation.feedback@1", "models@1"}
                or job.mutation_scope.independent
            )
        ):
            # The repo profile injects host routing even for file-only plugins.
            resolved_subagents = None
        elif use_host:
            from .mount_subagents import MountedSubagents

            if not job.paths.plugin_dir or "agents.isolated@1" not in manifest.needs:
                raise ValueError("host agents require a pinned plugin with agents.isolated@1")
            resolved_subagents = MountedSubagents(
                resolved_subagents,
                storage=storage if "storage@1" in manifest.needs else None,
                max_calls=job.params.get("max_agent_calls", 32),
                output=output_dir,
                plugin=Path(job.paths.plugin_dir),
                deadline=started + job.max_wall_clock_s - 15,
            )
        repo_sources: dict[str, tuple[str, Path]] = {}
        for repo_name, spec in job.frozen.repos.items():
            bundle_path = (shared_dir / spec.bundle).resolve()
            if not bundle_path.is_relative_to(shared_dir):
                raise ValueError(f"repo bundle escapes shared_dir: {spec.bundle!r}")
            repo_sources[repo_name] = (spec.sha, bundle_path)

        archive_dir = (shared_dir / job.frozen.archive_rel_path).resolve()
        if not archive_dir.is_relative_to(shared_dir):
            raise ValueError(f"archive path escapes shared_dir: {job.frozen.archive_rel_path!r}")

        dataset = verify_dataset(archive_dir, job.frozen.archive_rel_path, job.frozen.archive_sha)
        if "dataset.files@1" in manifest.needs and dataset is None:
            raise ValueError("dataset_required")
        granted = sorted(grants)
        state = LocalStateStore(input_dir=run_input_dir / "state", output_dir=output_dir / "state")
        artifacts = LocalArtifacts(output_dir=output_dir / "artifacts")
        needs_experience = bool(
            {
                "experience.tasks@1",
                "experience.candidates@1",
                "experience.sessions@1",
                "experience.feedback@1",
            }
            & set(granted)
        )
        experience = (
            LocalTaskArchive(
                archive_dir,
                dataset_files=dataset.root if dataset and dataset.root.name == "files" else None,
                experience_dir=run_input_dir / "experience",
            )
            if needs_experience
            else None
        )
        inherited = mounted_feedback(run_input_dir, job.frozen.candidate_diffs_sha256)
        if job.frozen.candidate_diffs_sha256 and (
            not job.frozen.feedback_sha256
            or not inherited
            or not isinstance(inherited, dict)
            or not inherited.keys() <= repo_sources.keys()
            or "repos.readonly@1" not in granted
            or not repo_scope
        ):
            raise ValueError("invalid inherited candidate")
        repos = (
            LocalRepoFactory(repo_sources, work_dir / "repos", scope=repo_scope, inherited=inherited)
            if "repos.readonly@1" in granted
            else None
        )
        parent_revision = load_parent_genome(
            run_input_dir / "parent_genome",
            default_revision=job.revision,
        )

        record = mounted_feedback(run_input_dir, job.frozen.feedback_sha256)
        workspace = None
        if sha := job.frozen.candidate_genome_sha256:
            from .genome_overlay import overlay

            parent_revision, workspace = overlay(run_input_dir, sha, parent_revision, record, job.params)
        ctx = build_context(
            parent=parent_revision,
            workspace=workspace,
            run_id=job.run_id,
            params=job.params,
            attempt=job.attempt,
            granted=granted,
            budget=Budget(max_usd=job.max_usd, max_wall_clock_s=job.max_wall_clock_s),
            state=state if "state.kv@1" in granted else None,
            dataset=dataset,
            evaluation_feedback=record,
            experience=experience,
            repos=repos,
            storage=storage,
            subagents=resolved_subagents,
            models=resolved_models,
            artifacts=artifacts,
            repo_mutation_scope=repo_scope,
        )

        summary = await strategy_factory().run(ctx)
        if not isinstance(summary, RunSummary):
            raise TypeError(f"strategy returned {type(summary)!r}, expected RunSummary")

        submitted = list(ctx.candidates.submitted.values())
        if len(submitted) > 1:
            raise ValueError("mount_v1 permits at most one candidate per strategy step")

        files: dict[str, str] = {}
        files["summary.json"] = _write_json(
            output_dir / "summary.json",
            {"summary": summary.summary, "metrics": summary.metrics},
        )
        for key in sorted(storage.written):
            files["storage/" + key.removeprefix("output/")] = _sha256_bytes(await storage.read(key))
        for state_key in sorted(state.written):
            rel = f"state/{state_key}.json"
            files[rel] = _sha256_bytes((output_dir / rel).read_bytes())
        for art_name in sorted(artifacts.by_name):
            rel = f"artifacts/{art_name}"
            files[rel] = _sha256_bytes((output_dir / rel).read_bytes())

        candidate_meta: dict[str, Any] | None = None
        if submitted:
            cand = submitted[0]
            if inherited and not inherited.keys() <= {patch.repo for patch in cand.repo_patches}:
                raise ValueError("candidate must include all inherited repositories")
            cid = candidate_id_of(cand)
            candidate_kind = (
                "mixed"
                if cand.patch is not None and cand.repo_patches
                else ("repo_patch" if cand.repo_patches else "genome")
            )
            candidate_meta = {
                "candidate_id": cid,
                "kind": candidate_kind,
                "scope_mode": cand.scope_mode,
                "rationale": cand.rationale,
                "evidence": list(cand.evidence),
            }
            if cand.patch is not None:
                files["candidate/genome_patch.json"] = _write_json(
                    output_dir / "candidate/genome_patch.json",
                    cand.patch.model_dump(mode="json", exclude_none=True),
                )
            if cand.repo_patches:
                patch_records: list[dict[str, Any]] = []
                for idx, rp in enumerate(cand.repo_patches):
                    diff_rel = f"candidate/patches/{idx:02d}_{rp.repo}.diff"
                    diff_path = output_dir / diff_rel
                    diff_path.parent.mkdir(parents=True, exist_ok=True)
                    diff_bytes = rp.unified_diff.encode("utf-8")
                    diff_path.write_bytes(diff_bytes)
                    files[diff_rel] = _sha256_bytes(diff_bytes)
                    patch_records.append(rp.to_json() | {"diff_file": diff_rel})
                files["candidate/repo_patches.json"] = _write_json(
                    output_dir / "candidate/repo_patches.json",
                    {"patches": patch_records},
                )

        result_payload: dict[str, Any] = {
            "io_mode": "mount_v1",
            "run_id": job.run_id,
            "stage": job.stage,
            "attempt": job.attempt,
            "ref": job.ref,
            "status": "completed",
            "candidate": candidate_meta,
            "files": files,
        }
        result_sha = _write_json(output_dir / "result.json", result_payload)
        _write_status(output_dir, status="completed", job=job)
        return {
            "io_mode": "mount_v1",
            "status": "ok",
            "result_file": "result.json",
            "result_sha256": result_sha,
        }
    except Exception as exc:
        _write_status(output_dir, status="failed", job=job, detail=f"{type(exc).__name__}: {exc}")
        raise


async def _execute_mounted_evaluate(
    job: MountJob,
    *,
    shared_dir: Path,
    run_input_dir: Path,
    work_dir: Path,
    output_dir: Path,
    manifest_path: Path | None,
) -> dict[str, Any]:
    try:
        mpath = manifest_path or Path(os.environ["EVOLUTION_EVALUATOR_MANIFEST"])
        manifest = EvaluationImageManifest.model_validate_json(mpath.read_bytes())
        if manifest.ref != job.ref:
            raise ValueError("mismatched evaluator manifest ref")
        module_name, symbol_name = manifest.entrypoint.split(":")
        evaluator = getattr(importlib.import_module(module_name), symbol_name)()
        eval_dir = output_dir / "evaluation"
        eval_dir.mkdir(parents=True, exist_ok=True)

        eval_payload = await evaluator.run_mounted(
            {
                "run_id": job.run_id,
                "attempt": job.attempt,
                "ref": job.ref,
                "shared_dir": str(shared_dir),
                "run_input_dir": str(run_input_dir),
                "work_dir": str(work_dir),
                "output_dir": str(eval_dir),
                "frozen": job.frozen.model_dump(mode="json"),
                "params": job.params,
            }
        )
        if not isinstance(eval_payload, dict) or eval_payload.get("kind") not in {"baseline", "comparison"}:
            raise ValueError("mounted evaluator must return dict with kind in {'baseline', 'comparison'}")

        files: dict[str, str] = {}
        report_rel = (
            "evaluation/baseline.json" if eval_payload["kind"] == "baseline" else "evaluation/comparison.json"
        )
        files[report_rel] = _write_json(output_dir / report_rel, eval_payload["report"])
        result_payload = {
            "io_mode": "mount_v1",
            "run_id": job.run_id,
            "stage": "evaluate",
            "attempt": job.attempt,
            "ref": job.ref,
            "status": "completed",
            "evaluation_kind": eval_payload["kind"],
            "report_file": report_rel,
            "files": files,
        }
        result_sha = _write_json(output_dir / "result.json", result_payload)
        _write_status(output_dir, status="completed", job=job)
        return {
            "io_mode": "mount_v1",
            "status": "ok",
            "result_file": "result.json",
            "result_sha256": result_sha,
        }
    except Exception as exc:
        _write_status(output_dir, status="failed", job=job, detail=f"{type(exc).__name__}: {exc}")
        raise
