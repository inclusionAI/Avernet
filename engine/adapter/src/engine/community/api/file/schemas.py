"""File router HTTP schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator


class ReadFileRequest(BaseModel):
    file_path: str


class RmTreeRequest(BaseModel):
    target_path: str


class RemovePathRequest(BaseModel):
    target_path: str


class ListDirRequest(BaseModel):
    dir_path: str
    recursive: bool = False


__all__ = [
    "ReadFileRequest",
    "RmTreeRequest",
    "RemovePathRequest",
    "ListDirRequest",
]


class EffectiveFileCountRequest(BaseModel):
    """Bounded literal build-ignore snapshot, separate from raw GET counting."""

    model_config = ConfigDict(extra="forbid")
    path: StrictStr = Field(max_length=4096)
    request_id: StrictStr = Field(min_length=1, max_length=128)
    paths: list[StrictStr]
    ignore_revision: StrictInt = Field(ge=0)
    count_mode: Literal["effective"]
    exclude_local_skills: StrictBool
    timeout_seconds: float = Field(default=2.0, gt=0, le=120, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def validate_policy(self):
        if self.exclude_local_skills:
            raise ValueError("local_skills_must_be_included")
        return self
