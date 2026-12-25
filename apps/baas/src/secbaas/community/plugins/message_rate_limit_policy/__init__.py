"""Bot-message rate limit policy provider plugins.

The community build ships the ``config_file`` provider, which resolves
per-bot budgets from the static ``message_rate_limit`` config section, and
``bot_qpm_config``, which reads ``baas_bot_qpm_config.ingress_qpm`` (a bot
without a positive value is unlimited). Enterprise overlays can register
additional selector options via
``register_plugin_option("message_rate_limit_policy_plugin", ...)``.
"""

from .bot_qpm_config import BotQpmConfigMessageRateLimitPolicyProvider
from .config_file import ConfigFileMessageRateLimitPolicyProvider

__all__ = [
    "BotQpmConfigMessageRateLimitPolicyProvider",
    "ConfigFileMessageRateLimitPolicyProvider",
]
