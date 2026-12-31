"""Product instantiation/enrollment and the product-aware L4 policy adapter."""

from injector import Binder, Module, provider, singleton

from agentclaw.community.core.task.context_collab.g1_secure_govern.authorization import (
    ContextCollabAuthorizerProtocol,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.context_service import (
    ContextService,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.context_service_protocol import (
    ContextServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.records import (
    ContextCollabRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_reader import (
    ProductProfileReader,
)
from agentclaw.community.core.task.context_collab.l6_products.open_enrollment import (
    ProductOpenEnrollmentServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.operations.contracts import (
    ProductInstantiationServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.operations.open_enrollment import (
    ProductOpenEnrollmentService,
)
from agentclaw.community.core.task.context_collab.l6_products.operations.open_enrollment_policy import (
    OpenEnrollmentCollaborationPolicy,
)
from agentclaw.community.core.task.context_collab.l6_products.operations.product_instantiation import (
    ProductInstantiationService,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.records import (
    ContextStatusRecord,
)
from agentclaw.community.core.task.context_collab.persistence.method_store import (
    MethodStoreProtocol,
)


from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.profile_repository import (
    SqlProductProfileRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.task_center.collab_sync import CollaborationSync
from agentclaw.community.core.task.task_center.task_service import TaskService
from agentclaw.community.core.task.task_discovery.frontend_url import (
    ConfigFrontendUrlProvider,
)
from agentclaw.community.core.task.task_runner.client.ports import OpenApiBotPort

from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)


class ContextCollabRuntimeModule(Module):
    def configure(self, binder: Binder) -> None:
        binder.install(ProductProfileRuntimeModule())
        binder.bind(
            ProductInstantiationServiceProtocol,
            to=ProductInstantiationService,
            scope=singleton,
        )
        binder.bind(
            ProductOpenEnrollmentServiceProtocol,
            to=ProductOpenEnrollmentService,
            scope=singleton,
        )

    @singleton
    @provider
    def task_projection(
        self,
        runtime: DslProductRuntime,
        tasks: TaskService,
        products: ProductProfileServiceProtocol,
        bot: OpenApiBotPort,
        frontend: ConfigFrontendUrlProvider,
    ) -> CollaborationSync:
        return CollaborationSync(
            runtime.storage, tasks, products, bot, frontend, runtime.artifact_reader
        )

    @singleton
    @provider
    def context_collab_product_catalog(
        self, repository: SqlProductProfileRepository
    ) -> ProductProfileReader:
        return repository

    @singleton
    @provider
    def l4_context_service(
        self,
        repository: ContextCollabRepositoryProtocol[ContextStatusRecord],
        authorizer: ContextCollabAuthorizerProtocol,
        catalog: ProductProfileReader,
        store: MethodStoreProtocol,
    ) -> ContextServiceProtocol:
        """L4 owns operations; the adapter retains G1/G4 and live Open checks."""
        return ContextService(
            repository,
            OpenEnrollmentCollaborationPolicy(catalog, authorizer, store),
            authorizer,
        )
