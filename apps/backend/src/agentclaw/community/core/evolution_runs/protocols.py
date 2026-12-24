import hashlib
import json
from abc import abstractmethod
from typing import Any, Literal, Protocol, runtime_checkable

from avernet_genome.models import BotRef
from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.core.evolution_bindings.delegation import Delegation


class RunReviewBody(BaseModel):
    """Record the current Bot owner's approval or rejection for one candidate revision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["approve", "reject"] = Field(
        description="Owner review decision: approve to start Genome promotion, or reject without applying."
    )
    reason: str = Field(
        min_length=1,
        max_length=1000,
        description="Auditable review reason recorded with the decision.",
    )
    revision: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$",
        description="Candidate Genome revision digest being approved or rejected.",
    )
    expected_parent: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$",
        description="Expected current Active Genome revision digest required before promotion.",
    )


class RunConflict(Exception):
    pass


class RunJournal(Protocol):
    def replay(self, submission: str, fingerprint: str) -> str | None: ...
    def submit(
        self, scope: str, submission: str, fingerprint: str, payload: dict, seconds: int
    ) -> str: ...
    def get(self, scope: str, run: str) -> dict | None: ...
    def page(self, scope: str, page: int, size: int) -> tuple[int, list[dict]]: ...
    def record_review(self, row: dict, decision: dict) -> dict: ...
    def complete_and_enqueue(
        self, row: dict, payload: dict, child: dict, seconds: int
    ) -> dict: ...

    def record_delivery(self, row: dict, receipt: dict | None) -> dict:
        """Fence a post-review receipt against the observed completed run."""
        ...
    def claim(self, scope: str) -> dict | None: ...
    def move(self, row: dict, state: str, payload: dict[str, Any]) -> dict: ...


def key(*parts):
    return hashlib.sha256(
        json.dumps(
            parts, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


@runtime_checkable
class EvolutionRunServiceProtocol(Protocol):
    @abstractmethod
    def journal_port(self) -> RunJournal: ...

    @abstractmethod
    def submit(
        self,
        env: str,
        tenant: str,
        bot: BotRef,
        operator: str,
        request_key: str,
        body: dict,
        profiles: dict[str, tuple[str, str, str]],
        *,
        delegation: Delegation | None = None,
        delegated_space: int | None = None,
    ) -> str: ...

    @abstractmethod
    async def review(
        self,
        row: dict,
        bot: BotRef,
        operator: str,
        body: RunReviewBody,
        profiles: dict[str, tuple[str, str, str]],
    ) -> dict: ...

    @abstractmethod
    def assignment(self, row: dict) -> dict: ...

    @abstractmethod
    async def finish(self, row: dict, result: dict, sandbox: str) -> dict: ...
