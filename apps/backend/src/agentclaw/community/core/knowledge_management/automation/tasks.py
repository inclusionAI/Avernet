"""Existing task worker registration for bounded per-library fills."""

from agentclaw.community.core.knowledge_management.automation.types import (
    POLICY_TASK,
)
from agentclaw.community.core.task_queue.types import Complete, Fail, Retry
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope


class KnowledgePolicyFillHandler:
    task_type = POLICY_TASK

    def __init__(self, executor, *, environment, app, enabled=True):
        self.executor, self.environment, self.app = executor, environment, app
        self.enabled = enabled

    def handle(self, payload):
        if (
            not isinstance(payload, dict)
            or set(payload)
            != {
                "version",
                "task_id",
                "space_id",
                "kb_id",
                "policy_revision",
                "environment",
                "app",
                "avernet_tenant",
            }
            or type(payload["version"]) is not int
            or payload["version"] != 1
            or payload["environment"] != self.environment
            or payload["app"] != self.app
            or any(
                type(payload[k]) is not int or payload[k] < 1
                for k in ("task_id", "space_id", "policy_revision")
            )
            or any(
                not isinstance(payload[k], str) or not payload[k]
                for k in ("kb_id", "avernet_tenant")
            )
        ):
            return Fail(error="invalid knowledge policy fill payload")
        if not self.enabled:
            return Retry(error="knowledge automation execution disabled")
        try:
            with avernet_tenant_scope(payload["avernet_tenant"]):
                self.executor.fill(payload)
            return Complete()
        except Exception:
            return Retry(error="knowledge policy fill pending")


class KnowledgePolicyFillRegistration(LifecycleBase):
    def __init__(self, registry, handler):
        self.registry, self.handler = registry, handler

    async def bootstrap(self):
        self.registry.register(self.handler)
