from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from avernet_genome.mutation_scope import FrozenMutationScope
from avernet_genome.patch_models import GenomePatch

from avernet_evolution.core.evolution_strategy.models import (
    Budget,
    Candidate,
    Completion,
    Operation,
    RepoMutationScope,
    RepoPatch,
    RunSummary,
    SubagentResult,
    TaskSummary,
    Verdict,
)


@runtime_checkable
class EvolutionStrategy(Protocol):
    """The sole strategy plugin port: one dispatch returns one summary."""

    async def run(self, ctx: StrategyContext) -> RunSummary: ...


class GenomeRevisionView(Protocol):
    id: str
    seq: str
    spec: dict[str, Any]

    @property
    def paths(self) -> tuple[str, ...]: ...

    async def read(self, path: str) -> bytes: ...
    async def lineage(self, depth: int = 10) -> list[str]: ...


class Workspace(Protocol):
    id: str
    base: str

    async def read(self, path: str) -> bytes: ...
    async def write(self, path: str, content: bytes) -> None: ...
    async def to_patch(self, *, rationale: str, evidence: tuple[str, ...] = ()) -> GenomePatch: ...


class WorkspaceFactory(Protocol):
    async def materialise(self, revision: str, *, key: str) -> Workspace: ...


class Candidates(Protocol):
    async def submit(self, candidate: Candidate) -> str: ...
    async def verdict(self, candidate_id: str) -> Verdict: ...


class Models(Protocol):
    async def complete(
        self, *, messages: list[Any], model: str | None = None, max_tokens: int = 4096
    ) -> Completion: ...


class DatasetFiles(Protocol):
    """Read only files inventoried in the bound version, relative to its source directory."""

    async def list_files(self) -> list[str]: ...
    async def read_file(self, path: str) -> bytes: ...


class ExperienceQuery(Protocol):
    async def candidates(self, *, limit: int = 10) -> list[dict[str, Any]]: ...

    async def sessions(self, *, days: int, limit: int = 500, revision: str | None = None) -> list[Any]: ...
    async def feedback(self, *, days: int, kinds: list[str] | None = None, limit: int = 500) -> list[Any]: ...
    async def list_tasks(self, *, ids: list[str] | None = None) -> list[TaskSummary]: ...
    async def read_file(self, task_key: str, rel_path: str) -> bytes: ...
    def task_tree(self) -> Path: ...

    def task_dir(self, task_key: str) -> Path: ...


class RunStateStore(Protocol):
    """Cross-run incremental state persisted even when zero candidates are submitted."""

    async def get(self, key: str) -> dict[str, Any] | None: ...
    async def put(self, key: str, value: dict[str, Any]) -> None: ...


class RepoWorkspace(Protocol):
    """Isolated local checkout of one pinned repository; edits become a validated RepoPatch."""

    name: str
    base_sha: str
    root: Path

    async def to_patch(self, *, rationale: str, evidence: tuple[str, ...] = ()) -> RepoPatch: ...


class RepoFactory(Protocol):
    async def list_repos(self) -> dict[str, str]: ...
    async def checkout(self, name: str, *, key: str) -> RepoWorkspace: ...


class SubagentRunner(Protocol):
    """Launches a fresh, blank-context subagent session isolated per role invocation."""

    async def run(
        self,
        *,
        role: str,
        prompt: str,
        workdir: Path | None = None,
        read_only: bool = True,
        max_turns: int = 20,
    ) -> SubagentResult: ...


class StrategyStorage(Protocol):
    async def read(self, key: str, *, offset: int = 0, limit: int | None = None) -> bytes: ...
    async def write(self, key: str, data: bytes) -> str: ...


class StrategySubagents(Protocol):
    """Explicit Skill/structured calls and legacy local workspace calls."""

    async def run(
        self,
        *,
        prompt: str = "",
        skill: str | None = None,
        inputs: dict[str, Any] | None = None,
        files: dict[str, str] | None = None,
        workspace: dict[str, Path] | None = None,
        role: str = "agent",
        workdir: Path | None = None,
        read_only: bool = True,
        max_turns: int = 20,
    ) -> SubagentResult: ...


class AgentRunner(Protocol):
    async def start(
        self,
        definition: str,
        *,
        workspace: Workspace,
        prompt: str,
        idempotency_key: str,
        timeout_s: int = 1800,
    ) -> str: ...


class TrainEvaluator(Protocol):
    async def add_train_cases(self, cases: list[dict[str, Any]]) -> list[str]: ...
    async def start_train(self, workspace: Workspace, *, idempotency_key: str) -> str: ...


class EvaluationFeedback(Protocol):
    """One explicitly bound evaluation of one candidate."""

    async def root_causes(self) -> dict[str, Any] | None: ...
    async def summary(self) -> dict[str, Any] | None: ...
    async def list_cases(self, *, outcome: str | None = None) -> list[dict[str, Any]]: ...
    async def get_case(self, case_id: str) -> dict[str, Any]: ...
    async def list_documents(self) -> list[str]: ...
    async def read_document(self, name: str) -> bytes: ...


class StrategyEvaluation(TrainEvaluator, EvaluationFeedback, Protocol):
    """Training and feedback have separate capability grants."""


class Operations(Protocol):
    async def get(self, op_id: str) -> Operation: ...
    async def cancel(self, op_id: str) -> None: ...
    async def wait(self, op_id: str, *, poll_s: float = 5) -> Operation: ...


class BudgetMeter(Protocol):
    def remaining(self) -> Budget: ...
    async def charge(self, usd: float, reason: str) -> None: ...


class RunLog(Protocol):
    async def info(self, message: str, **fields: object) -> None: ...
    async def warn(self, message: str, **fields: object) -> None: ...


class ArtifactSink(Protocol):
    async def put(self, name: str, content: bytes) -> str: ...


class CancellationToken(Protocol):
    def is_set(self) -> bool: ...


class StrategyContext(Protocol):
    run_id: str
    params: dict[str, Any]
    attempt: int
    granted: list[str]
    mutation_scope: FrozenMutationScope | None
    repo_mutation_scope: RepoMutationScope | None

    parent: GenomeRevisionView
    workspace: WorkspaceFactory
    budget: BudgetMeter
    log: RunLog
    artifacts: ArtifactSink
    cancelled: CancellationToken
    operations: Operations
    candidates: Candidates
    models: Models
    dataset: DatasetFiles
    experience: ExperienceQuery
    agents: AgentRunner
    evaluation: StrategyEvaluation
    state: RunStateStore
    repos: RepoFactory
    subagents: StrategySubagents
    storage: StrategyStorage

    @property
    def model(self) -> Models: ...
