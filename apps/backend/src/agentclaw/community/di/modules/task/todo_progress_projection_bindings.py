"""Dependency-injection bindings for Todo progress projection runtimes."""

from __future__ import annotations

from injector import Injector, Module, inject, provider, singleton

from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.task.todo_progress_projection import (
    TodoProgressProjectionRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.forum.shared.protocols import BbsLLMProtocol
from agentclaw.community.core.task.todos.platform_auto_progress_projection_service import (
    TodoPlatformAutoProgressProjectionService,
)
from agentclaw.community.core.task.todos.progress_projection_scheduler import (
    TodoProgressProjectionScheduler,
)
from agentclaw.community.core.task.todos.progress_projection_service import (
    TodoProgressProjectionService,
)
from agentclaw.community.core.task.todos.progress_summary import (
    TodoProgressLLMProtocol,
    TodoProgressLLMService,
)
from agentclaw.community.di.todo_config import TodoProgressProjectionConfig
from agentclaw.community.plugin_api.cache import CachePlugin


class TaskTodoProgressProjectionBindings(Module):
    """Assemble the shared projection services and the Todo scheduler."""

    @singleton
    @provider
    @inject
    def todo_progress_llm(self, injector: Injector) -> TodoProgressLLMProtocol:
        """Reuse the public BBS completion adapter as a composition detail."""
        return TodoProgressLLMService(injector.get(BbsLLMProtocol))

    @singleton
    @provider
    def todo_progress_projection_service(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
        llm: TodoProgressLLMProtocol,
    ) -> TodoProgressProjectionService:
        return TodoProgressProjectionService(
            todos=todos,
            product_profiles=product_profiles,
            projection=projection,
            llm=llm,
        )

    @singleton
    @provider
    def todo_platform_auto_progress_projection_service(
        self,
        todos: TodoRepositoryProtocol,
        product_profiles: ProductProfileServiceProtocol,
        projection: TodoProgressProjectionRepositoryProtocol,
        llm: TodoProgressLLMProtocol,
    ) -> TodoPlatformAutoProgressProjectionService:
        return TodoPlatformAutoProgressProjectionService(
            todos=todos,
            product_profiles=product_profiles,
            projection=projection,
            llm=llm,
        )

    @singleton
    @provider
    def todo_progress_projection_scheduler(
        self,
        projection: TodoProgressProjectionService,
        platform_auto_projection: TodoPlatformAutoProgressProjectionService,
        cache: CachePlugin,
        config: TodoProgressProjectionConfig,
    ) -> TodoProgressProjectionScheduler:
        return TodoProgressProjectionScheduler(
            projection, platform_auto_projection, cache, config
        )
