"""Single-case image process. The caller (not this process) owns sandbox isolation."""

import asyncio
import importlib
import json
import math
import os
import sys
from pathlib import Path

from avernet_evolution.evaluation_release import EvaluationImageManifest
from avernet_evolution.evaluation_sdk import (
    CaseOriginKind,
    Grade,
    RolloutRecord,
    Split,
    VerificationMethod,
)
from avernet_evolution.evaluation_wire import MAX_ASSIGNMENT_BYTES, EvaluationInput


async def evaluate(manifest: EvaluationImageManifest, job: EvaluationInput) -> dict:
    if job.evaluator != manifest.ref:
        raise ValueError("job does not address this evaluator")
    module, symbol = manifest.entrypoint.split(":")
    method = getattr(importlib.import_module(module), symbol)()
    if not isinstance(method, VerificationMethod) or (method.name, method.gene) != (
        manifest.ref,
        manifest.gene,
    ):
        raise ValueError("evaluation factory does not match manifest")
    cases = [c for c in method.cases if c.case_id == job.case_id]
    if len(cases) != 1 or cases[0].split not in {Split.VALIDATION, Split.REGRESSION, Split.SAFETY}:
        raise ValueError("unknown, duplicate or ineligible evaluation case")
    case = cases[0]
    if case.origin.kind == CaseOriginKind.STRATEGY:
        raise ValueError("independent evaluation excludes strategy-authored cases")
    rollout = await method.execute(job.bot, job.revision_id, case, job.seed)
    if not isinstance(rollout, RolloutRecord) or (rollout.case_id, rollout.revision_id, rollout.seed) != (
        job.case_id,
        job.revision_id,
        job.seed,
    ):
        raise ValueError("rollout does not match the assignment")
    grade = await method.grade(case, rollout)
    if (
        not isinstance(grade, Grade)
        or type(grade.score) not in (int, float)
        or not math.isfinite(grade.score)
        or not 0 <= grade.score <= 1
    ):
        raise ValueError("invalid evaluation score")
    # No verdict, free text, transcript, or promotion authority on this wire.
    return job.result_identity() | {"score": grade.score}


def main() -> None:
    raw = sys.stdin.buffer.read(MAX_ASSIGNMENT_BYTES + 1)
    if len(raw) > MAX_ASSIGNMENT_BYTES:
        raise ValueError("oversized evaluation assignment")
    manifest = EvaluationImageManifest.model_validate_json(
        Path(os.environ["EVOLUTION_EVALUATOR_MANIFEST"]).read_bytes()
    )
    print(
        json.dumps(asyncio.run(evaluate(manifest, EvaluationInput.model_validate_json(raw))), allow_nan=False)
    )


if __name__ == "__main__":
    main()
