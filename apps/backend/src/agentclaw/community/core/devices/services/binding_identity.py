"""Resolve a binding's Bot and authorize read/connection access."""

from collections.abc import Callable
from typing import Any

from agentclaw.community.core.access import admin_scopes
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.devices.errors import InvalidDeviceStatusError
from agentclaw.community.core.devices.models import OperatorContext
from agentclaw.community.core.devices.protocols import BotQueryProtocol
from agentclaw.community.core.devices.repository.record import DeviceBindingRecord
from agentclaw.community.log import get_logger

logger = get_logger()


def bot_for_binding(query: BotQueryProtocol, binding: DeviceBindingRecord) -> dict[str, Any] | None:
    """Draft bindings point to the Bot row; published bindings carry its entity.

    Supports both published service-Bot bindings (``device_props.bolt_id``) and
    eval-sandbox bindings (``device_props.bot_id``). Authorization must use the
    returned current Owner. Only genuinely unlinked historical bindings retain
    their standalone entity-based ownership rule.
    """
    try:
        bot = query.get_by_binding_id(binding.id)
    except Exception as exc:
        raise InvalidDeviceStatusError("Bot 信息查询失败，无法校验权限") from exc
    if bot is not None:
        return bot
    props = binding.device_props or {}
    bolt_id = props.get("bolt_id")
    bot_id = bolt_id or props.get("bot_id")
    if not bot_id:
        return None
    try:
        bot = query.get_by_id_and_entity(bot_id, binding.entity_id)
        if bot is None and not bolt_id and props.get("bot_id"):
            # Eval-sandbox bindings may be stamped with current owner_id after handoff.
            bot = query.get_by_id_and_owner(bot_id, binding.entity_id)
        return bot
    except Exception as exc:
        raise InvalidDeviceStatusError("Bot 信息查询失败，无法校验权限") from exc


def authorize_binding_read_access(
    *,
    record: DeviceBindingRecord,
    operator: OperatorContext,
    bot_query: BotQueryProtocol | None,
    collaborator_service_factory: Callable[[], Any | None],
    allow_super_admin: bool = False,
    denied_message: str = "非公开Bot只能获取本人或协作者设备的连接信息",
) -> dict[str, Any] | None:
    """Authorize read/connection access to a device binding and return its Bot.

    Allows:
    - Current Bot Owner (or ``record.entity_id`` for unlinked historical bindings)
    - Configured ``admin.super_admin`` when ``allow_super_admin=True``
    - Public Bot (``bot.get("public") == "1"``)
    - Bot collaborator with at least ``PermissionLevel.MEMBER``
    """
    bot = bot_for_binding(bot_query, record) if bot_query is not None else None
    current_owner_id = (bot or {}).get("owner_id") or record.entity_id
    if current_owner_id == operator.staff_id:
        return bot
    if allow_super_admin and operator.staff_id in admin_scopes.super_admin():
        return bot
    if bot is not None and bot.get("public") == "1":
        return bot
    if bot is None:
        raise InvalidDeviceStatusError("Bot 信息不存在，无法校验权限")

    bot_id = bot.get("bot_id")
    owner_id = bot.get("owner_id")
    logger.info(
        "[authorize_binding_read_access] Check collaborator: bot_id=%s, owner_id=%s, user_id=%s",
        bot_id,
        owner_id,
        operator.staff_id,
    )
    if not bot_id or not owner_id:
        raise InvalidDeviceStatusError("Bot 信息不完整，无法校验权限")

    collaborator_service = collaborator_service_factory()
    if not collaborator_service:
        raise InvalidDeviceStatusError("协作者服务不可用，无法校验权限")

    try:
        result = collaborator_service.check_collaborator_permission(
            bot_id=bot_id,
            owner_id=owner_id,
            user_id=operator.staff_id,
            required_level=PermissionLevel.MEMBER,
        )
    except Exception as exc:
        logger.warning(
            "[authorize_binding_read_access] Collaborator permission check failed: "
            "bot_id=%s, owner_id=%s, user_id=%s, error_type=%s",
            bot_id,
            owner_id,
            operator.staff_id,
            type(exc).__name__,
        )
        raise InvalidDeviceStatusError("协作者权限校验失败，无法校验权限") from exc
    if isinstance(result, dict) and result.get("has_permission") is True:
        return bot

    raise InvalidDeviceStatusError(denied_message)
