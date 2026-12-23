"""Bot evaluation inputs and their stable comparison fingerprint."""

import hashlib
import json

from typing import Annotated

from pydantic import StringConstraints, BaseModel, ConfigDict, Field, TypeAdapter


Turn = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: Turn | None = None
    turns: list[Turn] | None = Field(default=None, min_length=1, max_length=16)
    keywords: list[str] = Field(min_length=1, max_length=16)


def parse_cases(raw):
    rows = TypeAdapter(list[Case]).validate_python(raw)
    error = "expected 1-8 Bot cases with either prompt or turns and nonempty keywords"
    if not 1 <= len(rows) <= 8:
        raise ValueError(error)
    for row in rows:
        if len(row.model_fields_set & {"prompt", "turns"}) != 1 or not (
            row.prompt or row.turns
        ):
            raise ValueError(error)
        if any(not keyword or len(keyword) > 128 for keyword in row.keywords):
            raise ValueError(error)
    return tuple(row.model_dump(exclude_none=True) for row in rows)


def conditions(cases):
    return hashlib.sha256(
        json.dumps(cases, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
