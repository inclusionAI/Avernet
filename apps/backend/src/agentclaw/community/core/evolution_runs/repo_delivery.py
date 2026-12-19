"""Host-side repository PR delivery port and local Git patch verification applier.

Credentials to push branches or open pull requests live strictly on the host
delivery adapter (never inside an ARCA sandbox).
"""

from __future__ import annotations

import subprocess
import tempfile
from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from avernet_evolution.core.evolution_strategy.models import RepoPatch


@dataclass(frozen=True)
class PRDeliveryRequest:
    run_id: str
    candidate_id: str
    repo: str
    target_branch: str
    source_branch: str
    title: str
    body: str
    patch: RepoPatch
    auto_merge: bool = False


@dataclass(frozen=True)
class PRDeliveryReceipt:
    repo: str
    source_branch: str
    target_branch: str
    commit_sha: str
    pr_url: str | None = None
    auto_merge_enabled: bool = False


@runtime_checkable
class RepoPRDeliveryProtocol(Protocol):
    @abstractmethod
    def deliver(self, request: PRDeliveryRequest) -> PRDeliveryReceipt: ...


def verify_and_apply_repo_patch(
    repo_source: Path,
    patch: RepoPatch,
    *,
    branch_name: str,
    commit_message: str,
    dest_dir: Path | None = None,
) -> tuple[str, Path]:
    """Clone ``repo_source`` at ``patch.base_sha``, verify ``git apply --check``, apply and commit."""

    work_dir = dest_dir or Path(tempfile.mkdtemp(prefix=f"rsi-deliver-{patch.repo}-"))
    subprocess.run(
        ["git", "clone", "--quiet", str(repo_source), str(work_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(work_dir),
            "checkout",
            "--quiet",
            "-b",
            branch_name,
            patch.base_sha,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    patch_file = work_dir / ".rsi_candidate.patch"
    patch_file.write_text(patch.unified_diff, encoding="utf-8")
    try:
        subprocess.run(
            ["git", "-C", str(work_dir), "apply", "--check", str(patch_file)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(work_dir), "apply", str(patch_file)],
            check=True,
            capture_output=True,
            text=True,
        )
    finally:
        patch_file.unlink(missing_ok=True)

    subprocess.run(
        ["git", "-C", str(work_dir), "add", "--", *patch.changed_paths],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(work_dir),
            "-c",
            "user.name=Avernet RSI Delivery",
            "-c",
            "user.email=rsi-delivery@avernet.local",
            "commit",
            "--quiet",
            "-m",
            commit_message,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    commit_sha = subprocess.run(
        ["git", "-C", str(work_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return commit_sha, work_dir
