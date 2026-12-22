"""Lazy DSL-only configuration and assembly; no effect on legacy invocations."""

import json
from injector import Module, provider, singleton, Injector

from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.task.task_config.scheduler_owner import (
    CollaborationSchedulerOwner,
)
from agentclaw.community.core.task.context_collab.collaboration import CollaborationHost
from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff import (
    SkillBinding,
    HandoffSkillBindings,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.storage import (
    CollaborationStorage,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.settings import (
    CollaborationSettings,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
    UnavailableCollaborationHost,
)
from agentclaw.community.utils.env_utils import get_current_env

from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
    CollaborationTemplateAdmin,
    CollaborationTemplateAdminProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)

CONFIG_NAME = "context_collab_dsl_runtime"


class DslPlatformConfiguration:
    def __init__(self, repository: TaskConfigRepositoryProtocol | None):
        self.repository = repository

    def read(self):
        if self.repository is None:
            return {}
        row = self.repository.get_by_name(
            env=get_current_env(), config_name=CONFIG_NAME
        )
        if row is None:
            return {}
        if row.config_type != "single_string":
            raise Invalid(
                "DSL platform configuration requires single_string JSON document"
            )
        try:
            text = json.loads(row.config_value)
            value = json.loads(text) if type(text) is str else None
        except (ValueError, TypeError):
            raise Invalid("invalid DSL platform configuration JSON") from None
        if type(value) is not dict or set(value) - {
            "handoff_skills",
            "limits",
            "timeout_seconds",
            "host",
        }:
            raise Invalid("unknown DSL platform configuration field")
        return value

    def settings(self):
        data = self.read()
        if "handoff_skills" not in data:
            return None
        skills = data["handoff_skills"]
        if type(skills) is not dict or set(skills) - {
            "read_dependencies",
            "report_final",
            "report_error",
            "plan_next",
        }:
            raise Invalid("invalid DSL handoff skill slots")
        values = []
        for operation, binding in skills.items():
            if type(binding) is not dict or set(binding) != {"skill_name"}:
                raise Invalid("DSL skill binding requires only skill_name")
            values.append(SkillBinding(operation=operation, **binding))
        kwargs = {k: data[k] for k in ("limits", "timeout_seconds") if k in data}
        return CollaborationSettings(HandoffSkillBindings(tuple(values)), **kwargs)


class CollaborationDslModule(Module):
    def configure(self, binder):
        from .collaboration_host import CollaborationHostModule

        binder.install(CollaborationHostModule())

    @singleton
    @provider
    def configuration(self, injector: Injector) -> DslPlatformConfiguration:
        repository = (
            injector.get(TaskConfigRepositoryProtocol)
            if injector.binder.has_explicit_binding_for(TaskConfigRepositoryProtocol)
            else None
        )
        return DslPlatformConfiguration(repository)

    @singleton
    @provider
    def scheduler_owner(
        self, configuration: DslPlatformConfiguration
    ) -> CollaborationSchedulerOwner:
        return CollaborationSchedulerOwner(configuration.repository)

    @singleton
    @provider
    def runtime(
        self,
        db: DatabasePlugin,
        authorization: ProductRuntimeAuthorization,
        configuration: DslPlatformConfiguration,
        injector: Injector,
    ) -> DslProductRuntime:
        host = (
            injector.get(CollaborationHost)
            if injector.binder.has_explicit_binding_for(CollaborationHost)
            else UnavailableCollaborationHost()
        )
        from .collaboration_host import HostJournal

        artifact_journal = injector.get(HostJournal)
        owner = injector.get(CollaborationSchedulerOwner)
        storage = CollaborationStorage(db, authorization)
        storage.can_claim = owner.allowed
        runtime = DslProductRuntime(
            storage,
            host,
            None,
            settings_provider=configuration.settings,
            candidate_scopes=(
                injector.get(CandidateScopePolicy)
                if injector.binder.has_explicit_binding_for(CandidateScopePolicy)
                else CandidateScopePolicy({})
            ),
            artifact_reader=artifact_journal.artifacts,
        )
        runtime.worker.can_schedule = owner.allowed
        return runtime

    @singleton
    @provider
    def template_admin(
        self, runtime: DslProductRuntime
    ) -> CollaborationTemplateAdminProtocol:
        return CollaborationTemplateAdmin(runtime.templates)

    @singleton
    @provider
    def worker(self, runtime: DslProductRuntime) -> CollaborationWorker:
        return runtime.worker
