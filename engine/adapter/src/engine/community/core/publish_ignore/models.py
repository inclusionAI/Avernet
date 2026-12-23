"""Publish-ignore mutation contract and domain failures."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExpectedTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bot_id: str = Field(min_length=1, max_length=256)
    entity_id: str = Field(min_length=1, max_length=256)
    stage: Literal["draft", "verify", "online"]


class PublishIgnoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_target: ExpectedTarget
    operation: Literal["add", "remove"]
    path: str = Field(min_length=1, max_length=4096)
    request_id: str = Field(min_length=1, max_length=128)


class PublishIgnoreError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


class PublishIgnoreQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_target: ExpectedTarget
    request_id: str = Field(min_length=1, max_length=128)


class PublishSymlinkQuery(PublishIgnoreQuery):
    engine: Literal["openclaw", "claude_code"]
    paths: list[str] = Field(max_length=50000)
    cli_paths: list[str] = Field(max_length=50000)


class DraftPathsQuery(PublishIgnoreQuery):
    engine: Literal["openclaw", "claude_code"]
    ignored: list[str] = Field(max_length=50001)
    excludes: list[str] = Field(max_length=512)
    include_runtime_artifacts: bool = Field(default=False, strict=True)

    @field_validator("ignored")
    @classmethod
    def reserve_default_rule(cls, paths: list[str]) -> list[str]:
        if len(paths) > 50000 and "plugin-skills" not in paths:
            raise ValueError("only the default plugin-skills rule may exceed 50000 paths")
        return paths
