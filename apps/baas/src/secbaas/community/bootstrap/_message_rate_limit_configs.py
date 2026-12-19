"""Config schemas for OpenAPI message rate limiting.

Kept out of ``_configs`` to respect that module's size ratchet. Imported lazily
by ``_schema_defaults`` so subclass registration happens before defaults are
materialised.
"""

from __future__ import annotations

from pydantic import Field

from secbaas.community.core.service.message_rate_limit import (
    MessageRateLimitPolicySettings,
)

from ._configs import ConfigSchema


class MessageRateLimitConfig(ConfigSchema):
    """``user_config.message_rate_limit`` — OpenAPI message admission by bot.

    Disabled by default. When enabled a ``default`` budget is required and
    ``overrides`` replaces it for specific target bots, keyed by the normalized
    request ``bot_id``. This is deliberately independent from ``bot_qpm``:
    ``bot_qpm`` still governs concurrent running entries inside the run queue.
    """

    config_section = "message_rate_limit"
    enabled: bool = False
    namespace: str = Field(default="default", min_length=1)
    default: MessageRateLimitPolicySettings | None = None
    overrides: dict[str, MessageRateLimitPolicySettings] = Field(default_factory=dict)


class MessageRateLimitTbaseConfig(ConfigSchema):
    """TBaseProxy connection params for ``plugins.message_rate_limiter: tbase``.

    Endpoint and secret name are deployment-supplied; the open-source defaults
    stay empty so no internal service address or credential is baked in.
    """

    config_section = "message_rate_limit_tbase"
    mode: str = Field(default="exclusive", pattern=r"^(exclusive|shared)$")
    tenant: str = ""
    username: str = ""
    host: str = ""
    port: int = Field(default=6379, ge=1, le=65535)
    secret_name: str = ""
    socket_timeout: float = Field(default=0.25, gt=0)
    socket_connect_timeout: float = Field(default=0.25, gt=0)
    max_connections: int = Field(default=32, ge=1)
    key_prefix: str = Field(default="ratelimit", min_length=1)
