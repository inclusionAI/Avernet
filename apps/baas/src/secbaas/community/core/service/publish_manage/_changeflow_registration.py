"""Request-scoped ChangeFlow registration for newly created publishes."""

from collections.abc import Awaitable, Callable
from typing import Any

from secbaas.community.api.publish_manage import PublishType
from secbaas.community.core.repository.publish import PublishRecord
from secbaas.community.logger import get_logger

logger = get_logger("core-service")


async def register_publish_observer(
    *,
    tenant: str,
    env: str,
    publish_record: PublishRecord,
    publish_type: PublishType,
    operator: str,
    collect_batches: Callable[..., list[dict[str, Any]]],
    fire_register: Callable[..., Awaitable[None]],
) -> None:
    publish_id = publish_record.id
    # ChangeFlow observe-only register hook (P1 W2).
    # Register an online Create/Update publish so ChangeFlow opens a change
    # to observe it. Fire-and-await (change_id is needed by later batch/
    # terminal hooks), but never block the publish on a failure: an observer
    # error leaves extra_config without a cf.change_id and the later hooks
    # skip themselves.
    try:
        publish_stage = (publish_record.extra_config or {}).get("publish_stage")
        trigger_source = (publish_record.extra_config or {}).get("trigger_source")
        if trigger_source == "bot_self_heal":
            logger.info(
                "[cf] changeflow_skipped publish=%s trigger_source=%s",
                publish_id,
                trigger_source,
            )
            logger.info(
                "[notify] notification_skipped publish=%s trigger_source=%s reason=self_heal",
                publish_id,
                trigger_source,
            )
        elif publish_stage == "online" and publish_type.value in (
            "CREATE",
            "UPDATE",
            "RESTART",
        ):
            # Build the frozen release plan (stages/batches/targets) from
            # the just-persisted batch + record rows so the observer sees the
            # real device mapping, not an empty placeholder.
            cf_batches = collect_batches(tenant=tenant, env=env, publish_id=publish_id)
            await fire_register(
                tenant=tenant,
                env=env,
                publish_record=publish_record,
                publish_type_str=publish_type.value,
                batches=cf_batches,
                operator=operator,
            )
    except Exception:
        logger.warning(
            f"[cf] on_register failed for publish {publish_id}",
            exc_info=True,
        )
