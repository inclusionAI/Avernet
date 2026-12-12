"""Real Bot session adapter; identity and evidence remain independently governed."""

import asyncio
from dataclasses import asdict
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabNotFoundError as Missing,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutIdentityPort,
    RolloutEvidencePort,
    SessionRoute,
)


from agentclaw.community.log import get_logger
from .runtime_logging import runtime_logged, runtime_span

logger = get_logger()


class OpenApiRolloutExecution:
    def __init__(
        self,
        bot: OpenApiBotDeliveryPort,
        identities: RolloutIdentityPort,
        evidence: RolloutEvidencePort,
    ) -> None:
        self.bot, self.identities, self.evidence = bot, identities, evidence

    def require(self, execution_ref, acceptance_ref, stages):
        if execution_ref != "openapi-bot/v1":
            raise Invalid("unsupported Bot execution capability")
        if any(a.agent_type != "bot" for stage in stages for a in stage.candidates):
            raise Invalid("Bot execution does not support non-Bot stage candidates")
        self.evidence.require(acceptance_ref)

    @runtime_logged
    async def start(
        self, execution_ref, candidate, content, attempt, context, *, continuation=None
    ):
        if execution_ref != "openapi-bot/v1":
            raise Invalid("unsupported Bot execution capability")
        identity = await asyncio.to_thread(self.identities.resolve, candidate, context)
        if any(type(v) is not str or not v.strip() for v in asdict(identity).values()):
            raise Invalid("actual Bot/owner/runtime identity is incomplete")
        metadata = {
            "sender_options": {"from": identity.owner_id},
            "lifecycle_stage": identity.lifecycle_stage,
            "product_stage_attempt": attempt,
        }
        if continuation is not None:
            if (
                continuation.provider != "openapi_bot"
                or (identity.bot_id, identity.owner_id, identity.lifecycle_stage)
                != (
                    continuation.bot_id,
                    continuation.owner_id,
                    continuation.lifecycle_stage,
                )
                or not continuation.session_id.strip()
                or attempt == continuation.run_id
            ):
                raise Invalid(
                    "continuation does not match the original worker identity"
                )
            metadata["session_id"] = continuation.session_id
        logger.info(
            "CONTEXT_COLLAB， execution.dispatch.started attempt=%r provider=openapi_bot",
            attempt,
        )
        with runtime_span(
            "execution.dispatch.api",
            bot_id=identity.bot_id,
            attempt=attempt,
            metadata=metadata,
        ):
            result = await self.bot.send_message(
                bot_id=f"{identity.bot_id}:{identity.owner_id}",
                message=content,
                metadata=metadata,
            )
        if not result.session_id or not result.run_id:
            raise Invalid("Bot dispatch did not return a real session and run")
        if continuation is not None and result.session_id != continuation.session_id:
            raise Invalid("Bot continuation returned a different session")
        logger.info(
            "CONTEXT_COLLAB， execution.dispatch.returned attempt=%r route_complete=true",
            attempt,
        )
        return SessionRoute(
            "openapi_bot",
            result.session_id,
            identity.bot_id,
            identity.owner_id,
            identity.lifecycle_stage,
            result.run_id,
        )

    @runtime_logged
    async def resume(self, route, content, message_id, context):
        del context
        if (
            route.provider != "openapi_bot"
            or any(
                type(value) is not str or not value.strip()
                for value in asdict(route).values()
            )
            or type(content) is not str
            or not content.strip()
            or type(message_id) is not str
            or not message_id.strip()
        ):
            raise Invalid("persisted execution route or resume message is invalid")
        result = await self.bot.send_message(
            bot_id=f"{route.bot_id}:{route.owner_id}",
            message=content,
            metadata={
                "session_id": route.session_id,
                "lifecycle_stage": route.lifecycle_stage,
                "sender_options": {"from": route.owner_id},
            },
            message_id=message_id,
        )
        if not result.session_id or not result.run_id or result.run_id == route.run_id:
            raise Invalid("Bot resume did not return a new real run")
        if result.session_id != route.session_id:
            raise Invalid("Bot resume returned a different session")
        return SessionRoute(
            route.provider,
            result.session_id,
            route.bot_id,
            route.owner_id,
            route.lifecycle_stage,
            result.run_id,
        )

    @runtime_logged
    async def observe(self, route):
        if route.provider != "openapi_bot":
            raise Invalid("unsupported execution provider")
        observed = await self.bot.get_session_runtime_status(
            route.session_id,
            bot_id=f"{route.bot_id}:{route.owner_id}",
            lifecycle_stage=route.lifecycle_stage,
        )
        if not observed.found:
            raise Missing("persisted stage session was not found by its provider")
        if observed.session_id != route.session_id or observed.run_id != route.run_id:
            raise Invalid("provider observation belongs to another run/session")
        logger.info(
            "CONTEXT_COLLAB， execution.observe.returned attempt=%r provider_state=%s",
            route.run_id,
            observed.state,
        )
        return {
            "starting": "RUNNING",
            "running": "RUNNING",
            "final": "RUN_FINISHED",
            "error": "RUN_FAILED",
            "aborted": "RUN_FAILED",
        }[observed.state]

    @runtime_logged
    async def cancel(self, route):
        await self.bot.cancel_run(route.run_id)
        logger.info(
            "CONTEXT_COLLAB， execution.cancel.requested attempt=%r confirmed=false",
            route.run_id,
        )
        # The existing port acknowledges a request, not observed cancellation.
        return False

    @runtime_logged
    async def verify(
        self, acceptance_ref, route, conditions, artifacts, acceptances, context
    ):
        await self.evidence.verify(
            acceptance_ref, route, conditions, artifacts, acceptances, context
        )
