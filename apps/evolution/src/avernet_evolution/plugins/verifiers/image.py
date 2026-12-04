"""Trusted execution-plane adapter for one reviewed evaluator release. No host-Python fallback."""

import asyncio
from typing import Protocol
from uuid import uuid4

from avernet_evolution.evaluation_release import EvaluationImageManifest
from avernet_evolution.evaluation_sdk import (
    BotRef,
    Case,
    CaseOriginKind,
    ExecutorKind,
    Grade,
    RolloutRecord,
    Split,
    VerificationMethod,
)
from avernet_evolution.evaluation_wire import (
    MAX_ASSIGNMENT_BYTES,
    EvaluationInput,
    validated_score,
)
from avernet_evolution.image_identity import pinned_image


class EvaluationSandbox(Protocol):
    """Bound to one env/tenant. Reauthorize job.bot and mount only its assigned revision read-only.

    Launch exactly `image` per attempt; supply the serialized job via stdin. Return exit code and
    stdout only, bound stdout at source (MAX_RESULT_BYTES), and tear down on overflow/cancellation.
    Enforce isolation, credentials, resource limits and a deadline independent of this caller.
    """

    @property
    def executor_kind(self) -> ExecutorKind: ...

    async def run(self, image: str, job: EvaluationInput) -> tuple[int, bytes]: ...


def image_method(
    *, manifest: EvaluationImageManifest, image: str, cases: tuple[Case, ...], sandbox: EvaluationSandbox
) -> VerificationMethod:
    """`manifest` and `image` are the frozen release; `cases` come from the trusted profile, not stdout."""
    image = pinned_image(image)
    eligible = {Split.VALIDATION, Split.REGRESSION, Split.SAFETY}
    if (
        not cases
        or len({c.case_id for c in cases}) != len(cases)
        or any(
            c.split not in eligible or c.origin.kind == CaseOriginKind.STRATEGY or c.timeout_s <= 0
            for c in cases
        )
    ):
        raise ValueError("image evaluation needs independent, uniquely assigned cases with deadlines")

    async def execute(bot: BotRef, revision: str, case: Case, seed: int) -> RolloutRecord:
        if case not in cases:
            raise ValueError("case outside approved evaluation profile")
        job = EvaluationInput(
            assignment_id=uuid4().hex,
            evaluator=manifest.ref,
            bot=bot,
            revision_id=revision,
            case_id=case.case_id,
            seed=seed,
        )
        if len(job.model_dump_json().encode()) > MAX_ASSIGNMENT_BYTES:
            raise ValueError("oversized evaluation assignment")
        try:
            async with asyncio.timeout(case.timeout_s) as deadline:
                status, stdout = await sandbox.run(image, job)
        except TimeoutError:
            raise RuntimeError("evaluation sandbox deadline exceeded") from None
        except Exception:  # noqa: BLE001 - verdicts must never persist arbitrary provider messages
            raise RuntimeError("evaluation sandbox unavailable") from None
        if deadline.expired():  # Provider suppressed cancellation; never accept its late output.
            raise RuntimeError("evaluation sandbox deadline exceeded")
        if status != 0:
            raise RuntimeError("evaluation sandbox exited unsuccessfully")
        score = validated_score(job, stdout)
        return RolloutRecord(case.case_id, revision, seed, sandbox.executor_kind, grade=Grade(score))

    async def grade(case: Case, rollout: RolloutRecord) -> Grade:
        if rollout.case_id != case.case_id or rollout.grade is None:
            raise ValueError("missing assigned evaluation score")
        return rollout.grade

    return VerificationMethod(manifest.gene, manifest.ref, cases, execute, grade)
