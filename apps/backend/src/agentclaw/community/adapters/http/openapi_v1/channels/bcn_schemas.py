"""Safe legacy BCN Bot channel form and list contracts."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BcnBindingTarget(BaseModel):
    """Existing binding destination as visible to the authenticated Human."""

    type: Literal["bot", "group"] = Field(description="Kind of the bound BCN target.")
    id: str = Field(description="Full BCN target ID, including any Bot entity suffix.")
    name: str | None = Field(
        description="Current display name, null for unnamed targets."
    )


class BcnBindingConflictData(BaseModel):
    """Only present when the caller can read the existing target."""

    error_code: Literal["channel_binding_conflict"] = Field(
        description="The DingTalk Robot Code already has an active binding."
    )
    conflicting_target: BcnBindingTarget = Field(
        description="The original binding destination, without credentials or settings."
    )


class BcnBindingCreate(BaseModel):
    """Legacy Bot form fields; environment and target are server-resolved."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    robot_code: str = Field(
        min_length=1, description="DingTalk Robot Code and BCN account key."
    )
    client_id: str = Field(min_length=1, description="DingTalk app_key.")
    client_secret: str = Field(
        min_length=1,
        description="DingTalk app_secret; write-only.",
        json_schema_extra={"writeOnly": True},
    )
    forward_sender_identity: bool = Field(
        default=False, description="Forward the inbound Human sender identity."
    )
    final_display: Literal["merged", "final_only"] = Field(
        default="merged",
        description="Include intermediate output (merged) or only the final reply (final_only).",
    )
    enable_streaming_cards: bool = Field(
        default=False, description="Send streaming cards instead of ordinary messages."
    )
    card_template_id: str = Field(
        default="", description="Card template ID; required when streaming is enabled."
    )

    @model_validator(mode="after")
    def validate_card(self) -> "BcnBindingCreate":
        if self.enable_streaming_cards and not self.card_template_id:
            raise ValueError("card_template_id is required for streaming cards")
        return self

    def binding_config(self) -> dict:
        config = self.model_dump(exclude={"enable_streaming_cards", "card_template_id"})
        config["send_mode"] = (
            {
                "mode": "streaming_card",
                "card_template_id": self.card_template_id,
                "fallback_message_type": "markdown",
            }
            if self.enable_streaming_cards
            else {"mode": "normal", "message_type": "markdown"}
        )
        return config


class BcnBindingResponse(BaseModel):
    """One BCN binding or an explicitly unbound Backend configuration."""

    model_config = ConfigDict(from_attributes=True)
    id: str = Field(
        description="Opaque binding identifier; do not interpret as a numeric Channel ID."
    )
    target_id: str = Field(
        description="Actual BCN Bot target, retaining legacy composite identifiers."
    )
    account_ref: str = Field(
        description="BCN account key, normally the DingTalk Robot Code."
    )
    env: str = Field(
        description="BCN deployment environment; not the Bot publication stage."
    )
    status: str = Field(
        description="Read-only provider status, or unbound/binding_missing for local-only configurations."
    )
    config: dict[str, Any] = Field(
        description="Allowlisted form configuration without credentials or secret placeholders."
    )
    created_at: str | int | None = Field(
        default=None,
        description="Provider creation time, or null when unavailable. Numeric values are Unix seconds or milliseconds.",
    )
    managed_channel_id: int | None = Field(
        default=None,
        description="Linked Backend Channel ID, when this binding is managed by Backend.",
    )


class BcnBindingsResponse(BaseModel):
    """Exact addressed-Bot bindings and deployment callback information."""

    model_config = ConfigDict(from_attributes=True)
    items: list[BcnBindingResponse] = Field(
        description="Bindings deduplicated by binding ID; not by Robot Code."
    )
    target_id: str = Field(
        description="Canonical legacy composite target used for new bindings."
    )
    callback_url: str = Field(
        description="Callback address derived from the deployment's configured BCN host; empty if unconfigured."
    )
