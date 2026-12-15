"""Product Profile Service API. Result contracts are owned by its core module."""

from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
    CollaborationOptions as CollaborationOptions,
    DslProductProfile as DslProductProfile,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_mode import (
    CollabModeHandOff as CollabModeHandOff,
    CollabModeOpen as CollabModeOpen,
    CollabModeReact as CollabModeReact,
    CollabModeWorkflow as CollabModeWorkflow,
)

__all__ = ["ProductProfileServiceProtocol"]
