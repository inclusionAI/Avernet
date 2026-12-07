"""File router HTTP schemas."""
from __future__ import annotations

from pydantic import BaseModel, Field


class CountFilesRequest(BaseModel):
    path: str = Field(..., max_length=4096)
    request_id: str = Field(..., min_length=1, max_length=128)
    ignore_paths: list[str] = Field(default_factory=list)
    exclude_skills_local: bool = False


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
    "CountFilesRequest",
    "ReadFileRequest",
    "RmTreeRequest",
    "RemovePathRequest",
    "ListDirRequest",
]
