"""Smoke evaluator, not a behavioral quality or promotion test."""

import hashlib
from pathlib import Path

from avernet_evolution.evaluation_sdk import (
    Case,
    CaseOrigin,
    CaseOriginKind,
    ExecutorKind,
    Grade,
    RolloutRecord,
    Split,
    VerificationMethod,
)


def build() -> VerificationMethod:
    ref = "examples/persona-heading@1.0.0"
    case = Case(
        "persona-heading",
        ref,
        1,
        Split.VALIDATION,
        "sha256:" + hashlib.sha256(b"SOUL.md has a Markdown H1/v1").hexdigest(),
        CaseOrigin(CaseOriginKind.AUTHORED),
        "Markdown H1 present",
    )

    async def execute(bot, revision_id, case, seed):
        # Both the parent and the candidate can be presented at this same fixed path.
        lines = Path("persona/SOUL.md").read_text(encoding="utf-8").splitlines()
        score = float(any(line.startswith("# ") and line[2:].strip() for line in lines))
        return RolloutRecord(case.case_id, revision_id, seed, ExecutorKind.LOCAL_SANDBOX, grade=Grade(score))

    async def grade(case, rollout):
        return rollout.grade

    return VerificationMethod("persona", ref, (case,), execute, grade)
