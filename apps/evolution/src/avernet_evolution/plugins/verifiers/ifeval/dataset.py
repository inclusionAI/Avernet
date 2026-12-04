"""Pinned eight-case subset of Google Research IFEval; no downloads at runtime."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from avernet_evolution.smoke_profiles import IFEVAL_KEYS as KEYS

from ....core.evolution_verify import (
    Case,
    CaseOrigin,
    CaseOriginKind,
    JudgingSpec,
    Split,
)

COMMIT = "26d8ccdab6fec61b5c83ad6327ea8bda9e580288"
SHA256 = "67ffeee0fcb87c317c5b08a2de85557b4a7e96ada6178aa645b4954fe4b53d49"


@dataclass(frozen=True)
class Question:
    case: Case
    prompt: str
    instruction: str

    def score(self, answer: str) -> float:
        # Equivalent for these single-instruction rows to upstream strict
        # test_instruction_following_strict + CommaChecker / QuotationChecker.
        text = answer.strip()
        if self.instruction == "punctuation:no_comma":
            return float(bool(text) and "," not in text)
        if self.instruction == "startend:quotation":
            return float(len(text) > 1 and text[0] == text[-1] == '"')
        raise ValueError("unrecognized instruction")


def load_questions(path: Path) -> tuple[Question, ...]:
    with path.open("rb") as stream:
        data = stream.read(2_000_001)
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("unexpected IFEval file digest")
    rows = {row["key"]: row for row in map(json.loads, data.splitlines())}
    questions = []
    for i, key in enumerate(KEYS):
        row = rows[key]
        (instruction,) = row["instruction_id_list"]
        case = Case(
            case_id=f"ifeval-mini@1/{key}",
            suite_id="platform/ifeval-mini",
            suite_version=1,
            split=Split.VALIDATION if i < 4 else Split.REGRESSION,
            digest="sha256:" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest(),
            origin=CaseOrigin(CaseOriginKind.AUTHORED),
            name=f"IFEval {key}",
            timeout_s=120,
            grading=JudgingSpec(grader="ifeval-mini-strict@1", pass_threshold=1.0),
        )
        questions.append(Question(case, row["prompt"], instruction))
    return tuple(questions)
