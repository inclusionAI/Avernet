"""One attempt on the evaluator wire; no credentials, verdicts or free-text output."""

import json
from typing import Any

from avernet_genome.models import BotRef
from pydantic import BaseModel, ConfigDict, Field

MAX_ASSIGNMENT_BYTES = 16 * 1024
MAX_RESULT_BYTES = 4096


class EvaluationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    assignment_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    evaluator: str = Field(min_length=1, max_length=260)
    bot: BotRef
    revision_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    case_id: str = Field(min_length=1, max_length=256)
    seed: int = Field(strict=True, ge=0)

    def result_identity(self) -> dict[str, Any]:
        return self.model_dump(exclude={"bot"})


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def validated_score(job: EvaluationInput, stdout: bytes) -> float:
    """Treat even output from the SDK entrypoint as untrusted; never echo it in a verdict."""
    try:
        if len(stdout) > MAX_RESULT_BYTES:
            raise ValueError
        record = json.loads(stdout.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(record, dict):
            raise TypeError
        score = record.pop("score")
        # bool and float can otherwise compare equal to an integer seed.
        if type(record.get("seed")) is not int or record != job.result_identity():
            raise ValueError
        if type(score) not in (int, float) or not 0 <= score <= 1:
            raise ValueError
        return float(score)
    except (TypeError, ValueError, KeyError, RecursionError):
        raise ValueError("invalid evaluation result") from None
