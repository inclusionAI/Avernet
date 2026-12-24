"""Config schema for OpenAPI message rate limiting.

Kept out of ``_configs`` to respect that module's size ratchet. Imported lazily
by ``_schema_defaults`` so subclass registration happens before defaults are
materialised.

The TBase provider and its connection settings live in the OCB enterprise
overlay; community owns only the ``message_rate_limit`` admission config.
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
