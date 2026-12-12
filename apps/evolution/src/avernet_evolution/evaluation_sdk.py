"""Author-facing evaluation method contract. No platform clients or verdict authority."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from avernet_genome.models import BotRef

from .core.evolution_verify.enums import CaseCategory, CaseOriginKind, ExecutorKind, Split
from .core.evolution_verify.models import Case, CaseOrigin, Cost, Grade, JudgingSpec, RolloutRecord

__all__ = [
    "BotRef",
    "Case",
    "CaseCategory",
    "CaseOrigin",
    "CaseOriginKind",
    "Cost",
    "ExecutorKind",
    "Gene",
    "Grade",
    "JudgingSpec",
    "RolloutRecord",
    "Split",
    "VerificationMethod",
    "complete_text",
]

Gene = Literal["persona", "skills"]


@dataclass(frozen=True)
class VerificationMethod:
    """One versioned case set. The platform pairs revisions and decides the final verdict.

    execute(bot, revision_id, case, seed) observes one rollout; grade(case, rollout)
    scores it. Neither callback may promote a candidate or choose which Bot to evaluate.
    """

    gene: Gene
    name: str
    cases: tuple[Case, ...]
    execute: Callable[[BotRef, str, Case, int], Awaitable[RolloutRecord]]
    grade: Callable[[Case, RolloutRecord], Awaitable[Grade]]


async def complete_text(*, messages: list[dict[str, str]], max_tokens: int = 512) -> str:
    """One text turn on the deployment-pinned model. Only within an admitted image assignment."""
    from .plugins.model_turn import models

    adapter = models.get(None)
    if adapter is None:
        raise ValueError("evaluation model capability not granted")
    return (await adapter.complete(messages=messages, max_tokens=max_tokens)).text
