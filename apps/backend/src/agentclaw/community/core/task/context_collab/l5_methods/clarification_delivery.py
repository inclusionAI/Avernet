"""Deliver clarification results back to the Stage's frozen original session."""

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)


class UnavailableClarificationSessionDelivery:
    async def send(self, route: SessionRoute, message: str, message_id: str) -> None:
        del route, message, message_id
        raise Invalid("clarification session delivery is unavailable")


class OpenApiClarificationSessionDelivery:
    def __init__(self, delivery: OpenApiBotDeliveryPort) -> None:
        self._delivery = delivery

    async def send(self, route: SessionRoute, message: str, message_id: str) -> None:
        if route.provider != "openapi_bot":
            raise Invalid("unsupported clarification session provider")
        sent = await self._delivery.send_message(
            bot_id=f"{route.bot_id}:{route.owner_id}",
            message=message,
            metadata={
                "session_id": route.session_id,
                "lifecycle_stage": route.lifecycle_stage,
                "sender_options": {"from": route.owner_id},
            },
            message_id=message_id,
        )
        if sent.session_id != route.session_id:
            raise Invalid("clarification result was not delivered to the original session")
