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
    runtime: str | None = Field(default=None, description="Execution runtime paired with this opaque model identifier; null when unreported.")
    display_name: str | None = Field(default=None, description="Public display name when reported by the engine.")
    upstream_provider_id: str | None = Field(default=None, description="Stable upstream provider identifier.")
    upstream_provider_name: str | None = Field(default=None, description="Public upstream provider label.")
    model_provider: str | None = Field(default=None, description="Engine provider identifier, not a credential.")
    engine: list[str] | None = Field(default=None, description="Supported execution engines when reported by the model provider; null when unreported.")


__all__ = ["Model"]
