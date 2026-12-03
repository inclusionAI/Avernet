"""Exceptional config-only administration, separate from Profile lifecycle edits."""

import asyncio

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_config import (
    require_profile_config_actor,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
)
from agentclaw.community.log import get_logger

from .contracts import ProductProfileConfigAdminProtocol
from .ports import ProductProfileConfigRepository
from .profile_config_yaml import decode_config

logger = get_logger()


class ProductProfileConfigAdmin(ProductProfileConfigAdminProtocol):
    def __init__(self, repository: ProductProfileConfigRepository) -> None:
        self._repository = repository

    async def replace_config(self, profile_id: int, config: str) -> int:
        context = current_actor_context()
        require_profile_config_actor(context)
        positive_id(profile_id)
        try:
            # Validate the full document without rewriting its formatting or
            # substituting the default composition. No runtime grants are made.
            await asyncio.to_thread(decode_config, config)
            await asyncio.to_thread(
                self._repository.replace_config, profile_id, config, context
            )
        except Exception as exc:
            logger.warning(
                "CONTEXT_COLLAB_ERROR, product_profile.config.replace.failed profile_id=%d actor_id=%r error_type=%s",
                profile_id,
                context.actor.principal_id,
                type(exc).__name__,
            )
            raise
        logger.info(
            "CONTEXT_COLLAB， product_profile.config.replaced profile_id=%d actor_id=%r config_bytes=%d",
            profile_id,
            context.actor.principal_id,
            len(config.encode("utf-8")),
        )
        return profile_id
