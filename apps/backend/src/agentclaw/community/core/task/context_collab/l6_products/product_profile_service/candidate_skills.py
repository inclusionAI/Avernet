"""Send configured prerequisite-skill instructions, independently of task execution."""

import asyncio
from hashlib import sha256
import json

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    text,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutIdentityPort,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotError
from agentclaw.community.core.task.context_collab.runtime_logging import runtime_span
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant

from .stages_yaml import compile_stages
from ..relay_product import is_relay_profile_yaml

logger = get_logger()
CONFIG_NAME = "to_do_task_pre_install_skill"


class ProductProfileCandidateSkills:
    """Missing host ports are valid only while the instruction is unconfigured.

    A creation retry uses the persisted Profile and deterministic provider message
    IDs. This is message delivery, not installation verification or a Stage run.
    """

    def __init__(
        self,
        configs: TaskConfigRepositoryProtocol,
        env: str,
        bot: OpenApiBotDeliveryPort | None,
        identities: RolloutIdentityPort | None,
    ) -> None:
        self._configs, self._env = configs, env
        self._bot, self._identities = bot, identities

    async def notify(self, profile: ProductProfile, context: ActorContext) -> None:
        if is_relay_profile_yaml(profile.stages):
            # Relay candidates are discovered leg by leg; there is no static
            # candidate list to pre-install skills on.
            logger.info(
                "CONTEXT_COLLAB， product_profile.skills.skipped profile_id=%d reason=relay_dynamic_discovery",
                profile.id,
            )
            return
        row = await asyncio.to_thread(
            self._configs.get_by_name, env=self._env, config_name=CONFIG_NAME
        )
        if row is None:
            logger.info(
                "CONTEXT_COLLAB， product_profile.skills.skipped profile_id=%d reason=unconfigured",
                profile.id,
            )
            return
        if row.config_type != "single_string":
            raise Invalid(f"{CONFIG_NAME} requires a single_string task_config")
        try:
            message = json.loads(row.config_value)
        except (TypeError, ValueError):
            raise Invalid(f"{CONFIG_NAME} must contain a JSON string") from None
        if type(message) is not str:
            raise Invalid(f"{CONFIG_NAME} must contain a JSON string")
        if not message.strip():
            return
        stages = await asyncio.to_thread(compile_stages, profile.stages)
        candidates = dict.fromkeys(
            candidate
            for stage in stages
            for candidate in stage.candidates
            if candidate.agent_type == "bot"
        )
        if not candidates:
            return
        if self._bot is None or self._identities is None:
            raise Invalid("Profile required-skill Bot delivery is not configured")
        # Resolve the complete recipient set before sending any instruction.
        recipients = {}
        for candidate in candidates:
            identity = await asyncio.to_thread(
                self._identities.resolve, candidate, context
            )
            for value in (identity.bot_id, identity.owner_id, identity.lifecycle_stage):
                text(value, maximum=256)
            recipients[
                (identity.bot_id, identity.owner_id, identity.lifecycle_stage)
            ] = identity
        failures = 0
        for identity in recipients.values():
            key = json.dumps(
                [
                    get_current_avernet_tenant(),
                    self._env,
                    profile.id,
                    identity.bot_id,
                    identity.owner_id,
                    identity.lifecycle_stage,
                    message,
                ],
                ensure_ascii=False,
            )
            message_id = "profile-skills-" + sha256(key.encode("utf-8")).hexdigest()
            try:
                with runtime_span(
                    "product_profile.skills.dispatch.api",
                    profile_id=profile.id,
                    bot_id=identity.bot_id,
                    message_id=message_id,
                ):
                    await self._bot.send_message(
                        bot_id=f"{identity.bot_id}:{identity.owner_id}",
                        message=message,
                        metadata={
                            "sender_options": {"from": identity.owner_id},
                            "lifecycle_stage": identity.lifecycle_stage,
                            "product_profile_id": profile.id,
                            "product_capability": "pre-install-skills",
                        },
                        message_id=message_id,
                    )
            except OpenApiBotError as exc:
                failures += 1
                logger.error(
                    "CONTEXT_COLLAB_ERROR, product_profile.skills.failed profile_id=%d message_id=%s error_type=%s",
                    profile.id,
                    message_id,
                    type(exc).__name__,
                )
                continue
            logger.info(
                "CONTEXT_COLLAB， product_profile.skills.sent profile_id=%d message_id=%s",
                profile.id,
                message_id,
            )
        if failures:
            raise Invalid(
                f"required-skill message delivery failed for {failures} candidate Bot(s); "
                "Profile is saved; retry creation with the same name"
            )
