"""Fail-closed validation of ``mount_v1`` sandbox outputs and strategy params.

Backend never trusts bytes produced inside a sandbox: every referenced output
file must match its recorded SHA-256 digest, stay within the attempt prefix,
and every ``RepoPatch`` must match frozen base SHAs and ``RepoMutationScope``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from avernet_evolution.core.evolution_strategy.models import (
    RepoMutationScope,
    RepoPatch,
)
from avernet_evolution.core.evolution_strategy.params_schema import (
    validate as validate_params,
)


def merge_and_validate_params(
    params_schema: dict[str, Any] | None,
    binding_params: dict[str, Any] | None,
    run_params: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge binding default params with per-run overrides and validate against schema."""

    merged: dict[str, Any] = {}
    if binding_params:
        if not isinstance(binding_params, dict):
            raise ValueError("binding params must be a JSON object")
        merged.update(binding_params)
    if run_params:
        if not isinstance(run_params, dict):
            raise ValueError("run params must be a JSON object")
        merged.update(run_params)
    if params_schema is not None:
        problems = validate_params(merged, params_schema)
        if problems:
            raise ValueError(
                "strategy params failed schema validation: " + "; ".join(problems)
            )
    elif merged:
        raise ValueError(
            "strategy does not declare params_schema; non-empty params refused"
        )
    return merged


def _safe_rel(path: str) -> str:
    if not path or path.startswith("/") or "\\" in path:
        raise ValueError(f"invalid output relative path: {path!r}")
    parts = PurePosixPath(path).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"path traversal in sandbox output: {path!r}")
    return "/".join(parts)


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def verify_mounted_strategy_output(
    output_dir: Path,
    *,
    expected_run_id: str,
    expected_ref: str,
    frozen_repo_shas: dict[str, str],
    repo_scope: RepoMutationScope,
) -> dict[str, Any]:
    """Verify ``result.json``, file digests, incremental state, and repo patches."""

    root = output_dir.resolve()
    result_path = root / "result.json"
    if not result_path.is_file():
        raise ValueError("missing mount_v1 result.json")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if (
        result.get("io_mode") != "mount_v1"
        or result.get("run_id") != expected_run_id
        or result.get("ref") != expected_ref
        or result.get("status") != "completed"
    ):
        raise ValueError("mount_v1 result identity mismatch")

    files = result.get("files")
    if not isinstance(files, dict):
        raise ValueError("mount_v1 result missing file digest map")
    for rel, expected_digest in files.items():
        clean = _safe_rel(str(rel))
        target = (root / clean).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError(f"referenced output file missing or escaped: {rel!r}")
        actual = _sha256_bytes(target.read_bytes())
        if actual != expected_digest:
            raise ValueError(
                f"digest mismatch for {rel!r}: expected {expected_digest}, got {actual}"
            )

    state_doc: dict[str, Any] | None = None
    if "state/analyses/index.json" in files:
        state_doc = json.loads(
            (root / "state/analyses/index.json").read_text(encoding="utf-8")
        )

    summary_doc = (
        json.loads((root / "summary.json").read_text(encoding="utf-8"))
        if "summary.json" in files
        else None
    )

    validated_patches: list[RepoPatch] = []
    candidate = result.get("candidate")
    if candidate is not None and candidate.get("kind") == "genome":
        digest = files.get("candidate/genome_patch.json")
        if not digest:
            raise ValueError("missing verified Genome patch")
        candidate = {**candidate, "patch_sha256": digest}
    if candidate is not None and "candidate/repo_patches.json" in files:
        raw_patches = json.loads(
            (root / "candidate/repo_patches.json").read_text(encoding="utf-8")
        ).get("patches", [])
        if not isinstance(raw_patches, list) or not raw_patches:
            raise ValueError("candidate/repo_patches.json contains no patches")
        seen_repos = set()
        for item in raw_patches:
            repo = str(item["repo"])
            if repo in seen_repos:
                raise ValueError("duplicate repository patch")
            seen_repos.add(repo)
            if repo not in frozen_repo_shas:
                raise ValueError(f"patch targets unfrozen repository {repo!r}")
            if item["base_sha"] != frozen_repo_shas[repo]:
                raise ValueError(f"patch base_sha drift for {repo!r}")
            diff_rel = _safe_rel(str(item["diff_file"]))
            if diff_rel not in files:
                raise ValueError(
                    f"patch diff file {diff_rel!r} missing from verified file map"
                )
            diff_text = (root / diff_rel).read_text(encoding="utf-8")
            actual_digest = "sha256:" + hashlib.sha256(diff_text.encode()).hexdigest()
            if item.get("bundle_sha256") not in (None, actual_digest):
                raise ValueError("incorrect patch digest")
            patch = RepoPatch(
                repo=repo,
                base_sha=str(item["base_sha"]),
                unified_diff=diff_text,
                changed_paths=tuple(str(p) for p in item["changed_paths"]),
                rationale=str(item["rationale"]),
                evidence=tuple(str(e) for e in item["evidence"]),
                bundle_sha256=actual_digest,
            )
            for changed in patch.changed_paths:
                if not repo_scope.permits(patch.repo, changed):
                    raise ValueError(
                        f"sandbox candidate patch touches disallowed path {patch.repo}:{changed}"
                    )
            validated_patches.append(patch)

    return {
        "result": result,
        "summary": summary_doc,
        "state": state_doc,
        "candidate": candidate,
        "repo_patches": validated_patches,
    }
