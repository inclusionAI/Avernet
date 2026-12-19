"""Shared SDK 1 identity for independently built plugin images."""

import keyword
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .core.evolution_strategy.registration import SEMVER, STRATEGY_ID
from .core.evolution_strategy.snapshot import PREFIXES

# An explicit registry (optional numeric port), untagged repository, immutable digest.
_HOST_LABEL = r"[a-z0-9]+(?:-+[a-z0-9]+)*"
_REPO_PART = r"[a-z0-9]+(?:(?:[.]|__?|-+)[a-z0-9]+)*"
_IMAGE = re.compile(
    rf"{_HOST_LABEL}(?:[.]{_HOST_LABEL})*(?::[0-9]+)?(?:/{_REPO_PART})+@sha256:[0-9a-f]{{64}}"
)


def pinned_image(image: str) -> str:
    if not _IMAGE.fullmatch(image):
        raise ValueError("expected a registry/repository@sha256:<64 lowercase hex> image")
    return image


class PluginImageManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sdk: Literal[1]
    id: str = Field(max_length=128)
    version: str = Field(max_length=128)
    entrypoint: str = Field(max_length=256)

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    @field_validator("sdk", mode="before")
    @classmethod
    def check_sdk(cls, value):
        if type(value) is not int:
            raise ValueError("sdk must be the integer 1")
        return value

    @field_validator("id")
    @classmethod
    def check_id(cls, value: str) -> str:
        if not STRATEGY_ID.fullmatch(value) or value.startswith(PREFIXES):
            raise ValueError("expected owner/name outside the development snapshot namespaces")
        return value

    @field_validator("version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if not SEMVER.fullmatch(value):
            raise ValueError("expected a plugin version such as 1.0.0")
        return value

    @field_validator("entrypoint")
    @classmethod
    def check_entrypoint(cls, value: str) -> str:
        module, _, name = value.partition(":")
        if not all(
            p.isascii() and p.isidentifier() and not keyword.iskeyword(p) for p in [*module.split("."), name]
        ):
            raise ValueError("expected package.module:symbol")
        return value
