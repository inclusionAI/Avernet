from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Literal

from avernet_genome.patch_models import GenomePatch

from .path_glob import matches

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
ScopeMode = Literal["full", "repo_scoped"]


@dataclass(frozen=True)
class RunSummary:
    """Human-readable terminal summary of one strategy dispatch."""

    summary: str
    metrics: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.summary.strip():
            raise ValueError("RunSummary.summary must not be empty")
        for key, value in self.metrics.items():
            if not key.strip() or isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("RunSummary.metrics must map non-empty names to numbers")


class VerdictStatus(StrEnum):
    PENDING = "pending"
    ACCEPT = "accept"
    REJECT = "reject"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class AggregateScores:
    cases: int
    seeds: int
    mean_delta: float
    ci: tuple[float, float]

    def __post_init__(self) -> None:
        if self.cases < 0 or self.seeds < 0:
            raise ValueError("cases and seeds must be non-negative")
        if len(self.ci) != 2 or self.ci[0] > self.ci[1]:
            raise ValueError("ci must be an ordered pair")


@dataclass(frozen=True)
class Verdict:
    candidate: str
    status: VerdictStatus
    revision: str | None = None
    aggregates: dict[str, AggregateScores] = field(default_factory=dict)
    reasons: tuple[str, ...] = ()


def _validate_rel_path(path: str) -> str:
    if not path or path.startswith("/") or "\\" in path:
        raise ValueError(f"repo path must be a relative POSIX path: {path!r}")
    parts = PurePosixPath(path).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"repo path contains invalid segments: {path!r}")
    return "/".join(parts)


@dataclass(frozen=True)
class TaskSummary:
    """Lightweight task metadata returned by incremental archive discovery."""

    task_key: str
    app: str
    space_id: str
    dima_id: str
    title: str
    status: str
    terminal_eligible: bool
    evidence_fingerprint: str
    has_prs: bool = False
    has_sessions: bool = False

    def __post_init__(self) -> None:
        if not self.task_key.strip() or not self.evidence_fingerprint.strip():
            raise ValueError("TaskSummary requires non-empty task_key and evidence_fingerprint")


@dataclass(frozen=True)
class RepoPatch:
    """Validated unified diff targeting a pinned base commit in an external repository."""

    repo: str
    base_sha: str
    unified_diff: str
    changed_paths: tuple[str, ...]
    rationale: str
    evidence: tuple[str, ...]
    bundle_sha256: str | None = None

    def __post_init__(self) -> None:
        if not self.repo.strip() or "/" in self.repo or "\\" in self.repo:
            raise ValueError(f"invalid repository name: {self.repo!r}")
        if not _HEX40.fullmatch(self.base_sha):
            raise ValueError(f"RepoPatch.base_sha must be a 40-char lowercase git SHA: {self.base_sha!r}")
        if not self.unified_diff.strip():
            raise ValueError("RepoPatch.unified_diff must not be empty")
        if not self.changed_paths:
            raise ValueError("RepoPatch.changed_paths must not be empty")
        for path in self.changed_paths:
            _validate_rel_path(path)
        if not self.rationale.strip():
            raise ValueError("RepoPatch.rationale must not be empty")
        if self.bundle_sha256 is not None and not _SHA256.fullmatch(self.bundle_sha256):
            raise ValueError(f"invalid RepoPatch.bundle_sha256: {self.bundle_sha256!r}")

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "repo": self.repo,
            "base_sha": self.base_sha,
            "unified_diff": self.unified_diff,
            "changed_paths": list(self.changed_paths),
            "rationale": self.rationale,
            "evidence": list(self.evidence),
        }
        if self.bundle_sha256 is not None:
            payload["bundle_sha256"] = self.bundle_sha256
        return payload


@dataclass(frozen=True)
class RepoMutationScope:
    """Allowlist and deny rules for external repository patches (``repo:glob`` or ``*:glob``)."""

    allowlist: tuple[str, ...]
    pins: tuple[str, ...] = ()
    independent: bool = False

    @staticmethod
    def _matches(rule: str, repo: str, path: str) -> bool:
        if ":" not in rule:
            return False
        rule_repo, pattern = rule.split(":", 1)
        if rule_repo not in ("*", repo):
            return False
        if pattern.startswith("glob:"):
            # Wildcards cannot admit file names outside the reviewed repository
            # delivery contract. Bot asset names use a separate policy.
            return bool(re.fullmatch(r"[a-zA-Z0-9_+./-]+", path)) and matches(pattern[5:], path)
        if fnmatch.fnmatchcase(path, pattern):
            return True
        if pattern.startswith("**/"):
            return fnmatch.fnmatchcase(path, pattern[3:])
        return False

    def permits(self, repo: str, path: str) -> bool:
        normalized = _validate_rel_path(path)
        if self.independent:
            if normalized != path or any(part.casefold() == ".git" for part in path.split("/")):
                return False
            if any(self._matches(pin, repo, normalized) for pin in self.pins):
                return False
            for rule in self.allowlist:
                alias, _, pattern = rule.partition(":")
                if alias != repo:
                    continue
                if pattern == "**" or (pattern.endswith("/**") and path.startswith(pattern[:-2])):
                    return True
                if path.count("/") == pattern.count("/") and fnmatch.fnmatchcase(path, pattern):
                    return True
            return False
        if any(self._matches(pin, repo, normalized) for pin in self.pins):
            return False
        return any(self._matches(rule, repo, normalized) for rule in self.allowlist)


@dataclass(frozen=True)
class Candidate:
    patch: GenomePatch | None = None
    rationale: str = ""
    evidence: tuple[str, ...] = ()
    self_metrics: dict[str, float] = field(default_factory=dict)
    repo_patches: tuple[RepoPatch, ...] = ()
    scope_mode: ScopeMode = "full"

    def __post_init__(self) -> None:
        if not self.rationale.strip():
            raise ValueError("Candidate.rationale must not be empty")
        if self.patch is None and not self.repo_patches:
            raise ValueError("Candidate must include a GenomePatch or at least one RepoPatch")
        if self.scope_mode not in ("full", "repo_scoped"):
            raise ValueError(f"unsupported Candidate.scope_mode: {self.scope_mode!r}")
        if self.patch is not None:
            if self.patch.rationale != self.rationale:
                raise ValueError("Candidate.rationale must match patch.rationale")
            if tuple(self.patch.evidence) != self.evidence:
                raise ValueError("Candidate.evidence must match patch.evidence")
        for repo_patch in self.repo_patches:
            if repo_patch.rationale != self.rationale:
                raise ValueError("Candidate.rationale must match repo_patch.rationale")
            if tuple(repo_patch.evidence) != self.evidence:
                raise ValueError("Candidate.evidence must match repo_patch.evidence")


@dataclass(frozen=True)
class SubagentResult:
    """Output of one isolated, blank-context subagent execution."""

    role: str
    exit_status: ExitStatus
    text: str
    turns: int = 1
    cost_usd: float = 0.0
    transcript_artifact: str | None = None

    def __post_init__(self) -> None:
        if not self.role.strip():
            raise ValueError("SubagentResult.role must not be empty")
        if self.turns < 0 or self.cost_usd < 0:
            raise ValueError("SubagentResult turns and cost_usd must be non-negative")


class OperationKind(StrEnum):
    AGENT_SESSION = "agent_session"
    TRAIN_EVALUATION = "train_evaluation"


class OperationStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ExitStatus(StrEnum):
    COMPLETED = "completed"
    ERROR = "error"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class AgentResult:
    exit_status: ExitStatus
    transcript_artifact: str


@dataclass(frozen=True)
class TrainResult:
    score: float
    cases: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Operation:
    id: str
    kind: OperationKind
    status: OperationStatus
    result: AgentResult | TrainResult | None = None
    error: str | None = None
    cost_usd: float = 0.0


@dataclass(frozen=True)
class Budget:
    max_usd: float
    max_wall_clock_s: int
    max_rollouts: int | None = None
    max_tokens: int | None = None
    spent_usd: float = 0.0
    wall_clock_s: int = 0
    rollouts: int = 0
    tokens: int = 0


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True)
class Message:
    role: MessageRole
    content: str


MODEL_CALL_LIMIT = 8
MODEL_REQUEST_BYTES = 96 * 1024


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    cost_usd: float
