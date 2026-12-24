"""Todo follower dependency-injection bindings."""

from __future__ import annotations

from injector import Module, provider, singleton

from agentclaw.community.core.repository.protocols.task.todo_followers import (
    TodoFollowerRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_service_protocol import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.core.task.todos.notification_publisher_protocol import (
    TodoNotificationPublisherProtocol,
)
from agentclaw.community.core.task.todos.product_interaction_protocol import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.core.task.todos.product_state_sync_protocol import (
    TodoProductStateSyncServiceProtocol,
)
from agentclaw.community.core.task.todos.product_state_sync_service import (
    TodoProductStateSyncService,
)


class TodoFollowerBindings(Module):
    """Wire the follower-aware state-sync notification fan-out."""

    @singleton
    @provider
    def todo_product_state_sync_service(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        notifications: TodoNotificationPublisherProtocol,
        bot_teams: TodoBotTeamServiceProtocol,
        interactions: TodoProductInteractionServiceProtocol,
        followers: TodoFollowerRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> TodoProductStateSyncServiceProtocol:
        return TodoProductStateSyncService(
            todos=todos,
            product_profiles=product_profiles,
            notifications=notifications,
            bot_teams=bot_teams,
            interactions=interactions,
            followers=followers,
            space_access=space_access,
        )


__all__ = ["TodoFollowerBindings"]
