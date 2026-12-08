"""IFEval strict rules, applied to model answers with a frozen skill projection (not full Bot execution)."""

from pathlib import Path

from avernet_evolution.evaluation_sdk import (
    ExecutorKind,
    Grade,
    RolloutRecord,
    VerificationMethod,
    complete_text,
)
from avernet_evolution.plugins.verifiers.ifeval.dataset import load_questions
from avernet_evolution.smoke_profiles import SKILL


def build():
    questions = load_questions(Path(__file__).with_name("input_data.jsonl"))
    by_id = {q.case.case_id: q for q in questions}
    answers = {}

    async def execute(bot, revision_id, case, seed):
        answer = await complete_text(
            messages=[
                {
                    "role": "system",
                    "content": "You have the following meeting skill. Follow the user’s explicit output instructions.\n"
                    + Path(SKILL).read_text(encoding="utf-8"),
                },
                {"role": "user", "content": by_id[case.case_id].prompt},
            ],
            max_tokens=512,
        )
        answers[(case.case_id, revision_id, seed)] = answer
        return RolloutRecord(case.case_id, revision_id, seed, ExecutorKind.DEPLOYED_SANDBOX)

    async def grade(case, rollout):
        return Grade(
            by_id[case.case_id].score(answers.pop((case.case_id, rollout.revision_id, rollout.seed)))
        )

    return VerificationMethod(
        "skills", "examples/meeting-ifeval@1.0.0", tuple(q.case for q in questions), execute, grade
    )
