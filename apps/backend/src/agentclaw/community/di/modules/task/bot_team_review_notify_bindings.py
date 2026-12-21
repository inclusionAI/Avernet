"""Dependency bindings for Bot-team review notification delivery."""

from __future__ import annotations

import logging

from injector import Injector, Module, inject, provider, singleton

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todo_bot_team_review_notifications import (
    TodoBotTeamReviewNotificationRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.task_discovery.frontend_url import (
    ConfigFrontendUrlProvider,
)
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort
from agentclaw.community.core.task.todos.bot_team_review_notify_protocol import (
    TodoBotTeamReviewNotifyServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_review_notify_scheduler import (
    TodoBotTeamReviewNotifyScheduler,
)
from agentclaw.community.core.task.todos.bot_team_review_notify_service import (
    TodoBotTeamReviewNotifyService,
    UnavailableTodoBotTeamReviewNotifyService,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.di.modules.config_module import _block
from agentclaw.community.di.modules.task.bot_team_review_notify_config import (
    parse_todo_bot_team_review_notify_config,
)
from agentclaw.community.di.todo_config import TodoBotTeamReviewNotifySchedulerConfig
from agentclaw.community.plugin_api.cache import CachePlugin

logger = logging.getLogger("task.todo.bot_team_review_notify")


class TaskTodoBotTeamReviewNotifyBindings(Module):
    """Assemble the independent product-layer review notification scan."""

    @singleton
    @provider
    def todo_bot_team_review_notify_config(
        self,
    ) -> TodoBotTeamReviewNotifySchedulerConfig:
        return parse_todo_bot_team_review_notify_config(_block("todo"))

    @singleton
    @provider
    @inject
    def service(
        self,
        injector: Injector,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        spaces: SpaceAccessServiceProtocol,
        bots: BotRepository,
        frontend_url: ConfigFrontendUrlProvider,
        notifications: TodoBotTeamReviewNotificationRepositoryProtocol,
    ) -> TodoBotTeamReviewNotifyServiceProtocol:
        try:
            bot_port = injector.get(OpenApiBotPort)
        except Exception as exc:  # noqa: BLE001 - public deployments may omit transport
            logger.info(
                "[todo][bot-team-review-notify] OpenApiBotPort unavailable: %s",
                exc,
            )
            return UnavailableTodoBotTeamReviewNotifyService(str(exc))
        if bot_port is None:
            return UnavailableTodoBotTeamReviewNotifyService(
                "OpenApiBotPort resolved to None"
            )
        return TodoBotTeamReviewNotifyService(
            todos=todos,
            product_profiles=product_profiles,
            bot_teams=bot_teams,
            spaces=spaces,
            bots=bots,
            frontend_url=frontend_url,
            bot_port=bot_port,
            notifications=notifications,
        )

    @singleton
    @provider
    def scheduler(
        self,
        service: TodoBotTeamReviewNotifyServiceProtocol,
        cache: CachePlugin,
        config: TodoBotTeamReviewNotifySchedulerConfig,
    ) -> TodoBotTeamReviewNotifyScheduler:
        return TodoBotTeamReviewNotifyScheduler(service, cache, config)


__all__ = ["TaskTodoBotTeamReviewNotifyBindings"]
