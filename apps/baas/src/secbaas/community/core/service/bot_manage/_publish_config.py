"""Build publication configs from Bot management requests."""

from secbaas.community.api.bot_manage import BotConfig
from secbaas.community.api.publish_manage import (
    DEFAULT_CALLBACK_TIMEOUT_SECONDS,
    PublishConfig,
)


def create_publish_config(
    name: str,
    device_count: int,
    bot_config: BotConfig,
    callback_timeout_seconds: int,
) -> PublishConfig:
    return PublishConfig(
        bot_name=name,
        replica_desired=device_count,
        batch_capacity=min(5, device_count),
        cooldown_seconds=0,
        deploy_config=bot_config.deploy_config,
        callback_timeout_seconds=callback_timeout_seconds,
        auto_approve=bot_config.auto_approve_publish,
        publish_max_retry_times=bot_config.publish_max_retry_times or 0,
        publish_stage=bot_config.publish_stage,
        trigger_source=bot_config.trigger_source,
    )


def update_publish_config(
    name: str,
    device_count: int,
    stored_config: BotConfig,
    requested_config: BotConfig | None,
    template_uuid: str | None,
) -> PublishConfig:
    return PublishConfig(
        bot_name=name,
        replica_desired=device_count,
        batch_capacity=min(5, device_count) if device_count > 0 else 5,
        deploy_config=stored_config.deploy_config,
        callback_timeout_seconds=(
            requested_config.callback_timeout_seconds
            if requested_config is not None
            else None
        )
        or DEFAULT_CALLBACK_TIMEOUT_SECONDS,
        auto_approve=stored_config.auto_approve_publish,
        publish_max_retry_times=stored_config.publish_max_retry_times or 0,
        template_uuid=template_uuid,
        publish_stage=stored_config.publish_stage,
        trigger_source=requested_config.trigger_source
        if requested_config is not None
        else None,
    )
