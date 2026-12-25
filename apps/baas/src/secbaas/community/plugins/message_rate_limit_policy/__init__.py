"""Bot-message rate limit policy provider plugins.

The community build ships only the ``config_file`` provider, which resolves
per-bot budgets from the static ``message_rate_limit`` config section.
Enterprise overlays can register additional selector options via
``register_plugin_option("message_rate_limit_policy_plugin", ...)``.
"""

from .config_file import ConfigFileMessageRateLimitPolicyProvider

__all__ = ["ConfigFileMessageRateLimitPolicyProvider"]
