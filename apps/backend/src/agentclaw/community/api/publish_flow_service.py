"""Service API Protocol for the end-to-end publish workflow."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from agentclaw.community.core.service_bot.schemas.publish_failure import PublishFailure as PublishFailure

from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
)
from agentclaw.community.kernel.device_dto import ResourceSpecification


@runtime_checkable
class PublishFlowServiceProtocol(Protocol):
    """Service API for orchestrating publish/restart flows + progress sync."""

    def process(self, *args: Any, **kwargs: Any) -> Any: ...

    def restart_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def scale_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def retry(self, *args: Any, **kwargs: Any) -> Any: ...

    def retry_failed_devices(
        self, publish_id: int, *, operator: str, max_manual_retries: int = 3,
    ) -> dict:
        """Retry failed devices of this publication's existing BaaS workflow."""
        ...

    def describe_publish(self, *args: Any, **kwargs: Any) -> Any: ...

    def sync_scale_progress(self, *args: Any, **kwargs: Any) -> Any: ...

    def sync_restart_progress(self, *args: Any, **kwargs: Any) -> Any: ...

    async def execute_rollback(self, *args: Any, **kwargs: Any) -> Any: ...

    async def execute_restore_draft(self, *args: Any, **kwargs: Any) -> Any: ...

    async def eval_publish(
        self,
        publish_id: int,
        operator: str,
        biz_id: str = "",
        default_tag: str = "",
        template_uuid: str = "",
        ttl_seconds: int | None = None,
        migration_path: str | None = None,
        config_artifact: str | None = None,
        docker_image: str | None = None,
        resource_spec: ResourceSpecification | None = None,
        device_count: int = 1,
    ) -> dict[str, Any]:
        """Submit an eval deployment without advancing the main publication.

        Callers validate resource addressing and authorize the actor separately.
        Submission success is not readiness.
        ttl_seconds is the eval-zone safety-net window measured from the first
        observed container readiness (BaaS progress status SUCCESS), not from
        task enqueue. A deployment-phase safety net keeps the orphan bounded if
        readiness is never observed. None uses 86400 seconds (24 hours). It does
        not renew provider leases.
        resource_spec replaces template resource settings for this deployment only;
        None preserves existing defaults. Disk units/support are provider-defined.
        device_count is the number of BaaS deployment instances in this eval
        environment; 1 preserves prior behavior and provider-defined upper limits
        still apply.
        """
        ...

    def compose_eval_delivery(
        self,
        publish_record: BotPublishRecord,
        *,
        default_tag: str,
        device_provider: str,
    ) -> Any:
        """Compose the final EVAL delivery artifact for one evaluation instance."""
        ...

    def get_baas_publish_progress(
        self, *, baas_publish_id: int, include_devices: bool = True,
    ) -> dict[str, Any]:
        """Read BaaS workflow progress; callers authorize workflow access separately."""
        ...

    def rearm_eval_teardown_ttl(self, *, baas_publish_id: int) -> bool:
        """Start the eval TTL window from the first observed readiness.

        Called by readiness-aware callers (the public progress endpoint and the
        Quality task readiness poll). Best-effort: missing, claimed, or
        already-armed timers return ``False`` without failing the progress read.
        """
        ...

    def eval_teardown(
        self,
        bot_uuid: str,
        *,
        operator: str = "system",
        publish_id: int = 0,
        default_tag: str = "",
    ) -> dict[str, Any]:
        """Enqueue durable eval teardown; acceptance does not imply completion."""
        ...
