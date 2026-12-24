"""Typed configuration re-exports for bot-message rate limiting.

The settings models live in the policy-provider SPI so both core admission
logic and the community ``config_file`` provider share one schema.
"""

from __future__ import annotations

from secbaas.community.spi.message_rate_limit_policy import (
    MessageRateLimitPolicySettings,
    MessageRateLimitSettings,
)

__all__ = ["MessageRateLimitPolicySettings", "MessageRateLimitSettings"]
