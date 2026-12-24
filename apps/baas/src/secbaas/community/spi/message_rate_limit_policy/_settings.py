"""Typed configuration for bot-message rate limiting.

This section is independent from ``bot_qpm``: the two mechanisms answer
different questions (requests admitted at the OpenAPI edge vs concurrent
running entries inside the run queue) and never share keys or budgets.
"""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MessageRateLimitPolicySettings(BaseModel):
    """One budget: sustained QPS plus bucket capacity in requests."""

    model_config = ConfigDict(extra="forbid")
    rate: float = Field(gt=0, description="Sustained admissions per second.")
    burst: int = Field(ge=1, description="Bucket capacity in requests (>= 1).")


class MessageRateLimitSettings(BaseModel):
    """``user_config.message_rate_limit`` — disabled by default.

    When ``enabled`` is true a ``default`` budget is required; ``overrides``
    replaces it for specific bots, keyed by the request's target ``bot_id``
    (exact string match, after ``normalize_bot_id``).
    """

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    namespace: str = Field(default="default", min_length=1)
    default: MessageRateLimitPolicySettings | None = None
    overrides: dict[str, MessageRateLimitPolicySettings] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _require_string_override_keys(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        mapping = cast(dict[str, object], data)
        overrides = mapping.get("overrides")
        if overrides is None:
            return cast(object, data)
        if not isinstance(overrides, dict):
            raise ValueError("message_rate_limit.overrides must be a mapping")
        for key in cast(dict[object, object], overrides):
            if not isinstance(key, str):
                raise ValueError(
                    "message_rate_limit.overrides keys must be bot_id strings; "
                    f"got {type(key).__name__}"
                )
        return cast(object, data)

    @model_validator(mode="after")
    def _require_default_when_enabled(self) -> MessageRateLimitSettings:
        if self.enabled and self.default is None:
            raise ValueError(
                "message_rate_limit.enabled is true but message_rate_limit.default "
                "is unset: configure message_rate_limit.default.rate and .burst "
                "(no implicit unlimited default is applied)."
            )
        return self

    @model_validator(mode="after")
    def _validate_override_keys(self) -> MessageRateLimitSettings:
        """Reject keys that could never match a normalized request bot_id.

        A key with surrounding whitespace, a NUL, or nothing but blanks would
        load cleanly and then silently leave that bot on the *default* budget —
        exactly the silent fallback this feature otherwise refuses.
        """
        for key in self.overrides:
            if not key or key != key.strip() or "\x00" in key:
                raise ValueError(
                    f"message_rate_limit.overrides key {key!r} is malformed: "
                    "expected a non-empty bot_id without surrounding whitespace "
                    "or NUL characters"
                )
        return self
