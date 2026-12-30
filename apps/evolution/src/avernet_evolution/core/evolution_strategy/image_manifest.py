"""Image-baked strategy metadata. Parsing a manifest never loads plugin code."""

from typing import Any

from avernet_genome.mutation_scope import MutationSelector, parse_scope
from pydantic import Field, field_validator

from avernet_evolution.image_identity import PluginImageManifest, pinned_image

_IMAGE_NEEDS = {
    "experience.candidates@1",
    "experience.sessions@1",
    "experience.feedback@1",
    "experience.tasks@1",
    "dataset.files@1",
    "evaluation.feedback@1",
    "state.kv@1",
    "repos.readonly@1",
    "storage@1",
    "agents.isolated@1",
    "models@1",
    "candidates@1",
}


class StrategyImageManifest(PluginImageManifest):
    needs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    params_schema: dict[str, Any] | None = None
    mutation_capability: tuple[MutationSelector, ...] | None = None

    @field_validator("needs")
    @classmethod
    def check_needs(cls, value):
        if value.keys() - _IMAGE_NEEDS or any(value.values()):
            raise ValueError("unsupported image strategy capability or capability arguments")
        return value

    @field_validator("mutation_capability")
    @classmethod
    def check_scope(cls, value):
        return None if value is None else parse_scope(value)

    def registration_payload(self, image: str) -> dict[str, Any]:
        """Build the existing registry wire record, not a new strategy identity."""
        return self.model_dump(mode="json", exclude={"entrypoint", "sdk"}, exclude_none=True) | {
            "runtime": {"kind": "job_worker", "image": pinned_image(image)}
        }
