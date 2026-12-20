"""Bot evaluation inputs and their stable comparison fingerprint."""

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=4000)
    keywords: list[str] = Field(min_length=1, max_length=16)


def parse_cases(raw):
    rows = TypeAdapter(list[Case]).validate_python(raw)
    error = "expected 1-8 single-turn Bot cases with nonempty keywords"
    if not 1 <= len(rows) <= 8:
        raise ValueError(error)
    for row in rows:
        if any(not keyword or len(keyword) > 128 for keyword in row.keywords):
            raise ValueError(error)
    return tuple(row.model_dump() for row in rows)


def conditions(cases):
    return hashlib.sha256(
        json.dumps(cases, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
