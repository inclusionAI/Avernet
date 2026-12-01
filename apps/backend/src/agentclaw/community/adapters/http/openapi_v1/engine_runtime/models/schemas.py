"""Request/response models for the models group."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Model(BaseModel):
    """A model the bot's engine can route to."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "model_id": "openai/gpt-5.3",
                "name": "GPT-5.3",
                "provider": "openai",
            }
        }
    )

    model_id: str = Field(
        description="Model identifier. Provider-qualified ids contain a slash "
        "(e.g. 'openai/gpt-5.3'); pass the value verbatim in the path of the "
        "single-model endpoint."
    )
    name: str = Field(description="Display name; may be empty.")
    provider: str = Field(description="Provider name; may be empty.")

    runtime: str | None = Field(default=None, description="Execution engine, not provider identity.")
    display_name: str | None = Field(default=None, description="Friendly model display name.")
    upstream_provider_id: str | None = Field(default=None, description="Configured upstream provider ID.")
    upstream_provider_name: str | None = Field(default=None, description="Configured upstream display name.")
    model_provider: str | None = Field(default=None, description="Runtime provider configuration name.")


__all__ = ["Model"]
