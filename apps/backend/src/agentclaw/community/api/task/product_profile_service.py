"""Product Profile Service API. Result contracts are owned by its core module."""

from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
    CollaborationOptions as CollaborationOptions,
    DslProductProfile as DslProductProfile,
)

__all__ = ["ProductProfileServiceProtocol"]
