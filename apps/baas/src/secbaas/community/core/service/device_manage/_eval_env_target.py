"""Select the TeClaw CREATE identity from the delivery tag and BaaS device metadata."""

from typing import Any


def _teclaw_create_target(
    bot_config: dict[str, Any] | None, bot_uuid: object
) -> tuple[dict[str, Any] | None, str | None]:
    """Only the Eval zone replaces the source identity, including its main slot."""
    if not bot_config:
        return bot_config, None
    ext = bot_config.get("engine_ext")
    if not isinstance(ext, dict) or ext.get("default_tag") != "eval":
        return bot_config, None
    if not isinstance(bot_uuid, str) or not bot_uuid.strip():
        raise ValueError("TeClaw Eval CREATE requires the environment bot_uuid")

    # Do not mutate the persisted artifact or strip unrelated owner/resource fields.
    config = bot_config.copy()
    config.pop("bot_id", None)
    config["engine_ext"] = ext.copy()
    config["engine_ext"].pop("bot_id", None)
    return config, bot_uuid
