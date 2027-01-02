"""Composition binding for SkillCenter publication service construction.

Kept out of ``skill_center_module`` (its module file is already at the
architecture line cap) following the same decomposition as
``LocalSkillUploadBindings``: ``SkillCenterModule`` lists this mixin among
its bases, so production and the testing profiles compose identically.
"""

from __future__ import annotations

from injector import Injector, inject, provider, singleton

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.skill_center import SkillRepository
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.skill_center.factories import SkillServiceFactory
from agentclaw.community.core.skill_center.services.skill_publish_service import (
    SkillPublishService,
)
from agentclaw.community.core.skill_center.services.skill_propagation_service import (
    SkillPropagationService,
)
from agentclaw.community.plugin_api.object_storage import ObjectStoragePlugin
from agentclaw.community.plugin_api.skill_center_client import SkillCenterClient


class SkillPublishBindings:
    """Bind the concrete publication service; protocol alias stays in
    ``skill_center_protocols`` and injects this concrete key."""

    @singleton
    @provider
    @inject
    def skill_publish_service(
        self,
        skill_repo: SkillRepository,
        skill_center_client: SkillCenterClient,
        oss_client: ObjectStoragePlugin,
        propagation_service: SkillPropagationService,
        bot_repo: BotRepository,
        skill_service_factory: SkillServiceFactory,
        injector: Injector,
    ) -> SkillPublishService:
        return SkillPublishService(
            skill_repo=skill_repo,
            skill_center_client=skill_center_client,
            oss_client=oss_client,
            propagation_service=propagation_service,
            bot_repo=bot_repo,
            skill_service_factory=skill_service_factory,
            # Lazy resolver lookup keeps any future DeviceContextResolver
            # cycle from pulling this singleton into construction order.
            device_context_resolver_provider=lambda: injector.get(
                DeviceContextResolver
            ),
        )
