"""Bot-message rate limiter provider plugins.

The community build ships only the ``noop`` provider. The production TBase
provider lives in the OCB enterprise overlay
(``secbaas.enterprise.plugins.message_rate_limiter.tbase``) and is registered
as an extra selector option, mirroring ``cache_plugin``.
"""

from .noop import NoopMessageRateLimiter

__all__ = ["NoopMessageRateLimiter"]
