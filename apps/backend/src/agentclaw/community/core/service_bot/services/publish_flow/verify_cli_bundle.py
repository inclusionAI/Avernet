"""Backfill the frozen market bundle after a verify runtime converges."""

from typing import Any

from agentclaw.community.core.acli_clis.bundle_packer import CliBundlePacker
from agentclaw.community.core.acli_clis.bundle_state import (
    MARKET_CLI_PLATFORM,
    bundle_matches,
    bundle_metadata,
    frozen_market_codes,
)
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishStatus,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.core.task_queue.services.task_queue_service import (
    TaskQueueService,
)
from agentclaw.community.core.task_queue.types import Complete, Reschedule, TaskOutcome
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import (
    avernet_tenant_scope,
    get_current_avernet_tenant,
)

logger = get_logger()
_TASK_TYPE = "publish.verify_cli_bundle"
_DEADLINE_SECONDS = 30 * 60
_PACKABLE_STATUSES = {
    PublishStatus.VALIDATING,
    PublishStatus.ONLINE_PUB,
    PublishStatus.SUCCESS,
}


def _pending_metadata(ext: dict) -> dict:
    metadata = ext.get("managed_cli") or {}
    if metadata.get("platform_key") == MARKET_CLI_PLATFORM and frozen_market_codes(
        metadata
    ):
        if not bundle_matches(metadata):
            return metadata
    return {}


def schedule_verify_cli_bundle(
    queue: TaskQueueService,
    *,
    record: BotPublishRecord,
    ext: dict,
) -> None:
    if not _pending_metadata(ext):
        return
    try:
        queue.enqueue(
            _TASK_TYPE,
            {"publish_id": record.id, "tenant": get_current_avernet_tenant()},
            _DEADLINE_SECONDS,
            idempotency_key=f"verify-cli-bundle:{record.id}",
        )
    except Exception as error:
        logger.warning(
            "cli_verify_bundle_schedule_failed publish_id=%s error_type=%s",
            record.id,
            type(error).__name__,
        )


class VerifyCliBundleTask:
    task_type = _TASK_TYPE

    def __init__(
        self,
        publishes: BotPublishRepositoryProtocol,
        bindings: DeviceBindingRepository,
        packer: CliBundlePacker,
    ) -> None:
        self._publishes = publishes
        self._bindings = bindings
        self._packer = packer

    def handle(self, payload: dict[str, Any] | None) -> TaskOutcome:
        if not payload:
            return Complete()
        publish_id = int(payload["publish_id"])
        try:
            with avernet_tenant_scope(payload["tenant"]):
                return self._backfill(publish_id)
        except Exception as error:
            logger.warning(
                "cli_verify_bundle_failed publish_id=%s error_type=%s",
                publish_id,
                type(error).__name__,
            )
            return Complete()

    def _backfill(self, publish_id: int) -> TaskOutcome:
        record = self._publishes.get_by_id(publish_id)
        if not record or record.status not in _PACKABLE_STATUSES:
            return Complete()
        ext = record.ext or {}
        metadata = _pending_metadata(ext)
        binding_id = (ext.get("binding") or {}).get(PublishStage.VERIFY.value)
        if not metadata or not binding_id:
            return Complete()
        binding = self._bindings.get_by_id(binding_id)
        if not binding or binding.status != "ACTIVE":
            return Complete()
        codes = frozen_market_codes(metadata)
        result = self._packer.pack_for_publish(
            bot_uuid=binding.device_id,
            device_affinity=record.owner_id,
            tenant=get_current_avernet_tenant(),
            env=record.env,
            bot_pk=record.source_bot_pk,
            stage=PublishStage.VERIFY,
            platform_key=MARKET_CLI_PLATFORM,
            cli_codes=codes,
        )
        if result.bundle is None:
            logger.warning(
                "cli_verify_bundle_skipped publish_id=%s status=%s",
                publish_id,
                result.status,
            )
            return Complete()
        latest = self._publishes.get_by_id(publish_id)
        if not latest or latest.status not in _PACKABLE_STATUSES:
            return Complete()
        latest_ext = latest.ext or {}
        current = _pending_metadata(latest_ext)
        if (
            frozen_market_codes(current) != codes
            or (latest_ext.get("binding") or {}).get(PublishStage.VERIFY.value)
            != binding_id
        ):
            return Complete()
        updated = self._publishes.compare_and_set_ext(
            publish_id=publish_id,
            expected_ext=latest.ext,
            ext={
                **latest_ext,
                "managed_cli": {**current, **bundle_metadata(result.bundle)},
            },
        )
        return Complete() if updated else Reschedule(5)
