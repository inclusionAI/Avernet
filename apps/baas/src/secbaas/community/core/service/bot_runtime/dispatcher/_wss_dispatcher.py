"""DefaultBotWssDispatcher — WebSocket connection resolution.

Extends BaseDispatcher to dispatch WebSocket connections to a bot's active device.
Supports both auto-selection (default) and targeted device selection via device_uuid.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from secbaas.community.api.bot_runtime import (
    BotNotFoundError,
    BotWssDispatcher,
    NoActiveDevicesError,
    NoDevicesFoundError,
    WsConnectionInfo,
)
from secbaas.community.core.service.paas import PaasServiceFacade
from secbaas.community.core.utils.env_utils import get_current_env
from secbaas.community.logger import get_logger

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot import BotRepository
    from secbaas.community.core.repository.device import DeviceRepository

from ._base_dispatcher import (
    BotBaseDispatcher,
)

logger = get_logger("core-service")


class DefaultBotWssDispatcher(BotBaseDispatcher, BotWssDispatcher):
    """WebSocket connection resolution for a bot.

    Implements WssDispatcher protocol for WS connection resolution.
    Inherits __init__ and _resolve_bot_device from BaseDispatcher.
    """

    def __init__(
        self,
        bot_repo: BotRepository,
        device_repo: DeviceRepository,
        paas_facade: PaasServiceFacade,
    ):
        super().__init__(bot_repo, device_repo, paas_facade)

    async def dispatch_bot_ws_conn_info(
        self,
        bot_uuid: str,
        port: int,
        path: str,
        tenant: str,
        device_affinity: str | None = None,
        device_uuid: str | None = None,
        ws_conn_mode: str | None = None,
    ) -> WsConnectionInfo:
        """Dispatch WebSocket connection info for a bot.

        When device_uuid is provided, resolves connection for that specific device.
        When device_uuid is absent, auto-selects an active device (existing behavior).
        """
        env = get_current_env()
        if device_uuid is not None:
            return await self._dispatch_for_specific_device(
                bot_uuid=bot_uuid,
                device_uuid=device_uuid,
                tenant=tenant,
                port=port,
                path=path,
                ws_conn_mode=ws_conn_mode,
            )

        # Auto-select flow (existing behavior)
        logger.info(
            f"Dispatching WS connection: bot_uuid={bot_uuid}, port={port}, path={path}"
        )

        _, _, paas_device_id = await self._resolve_bot_device(
            bot_uuid=bot_uuid,
            tenant=tenant,
            env=env,
            device_affinity=device_affinity,
        )

        logger.info(f"Using paas_device_id: {paas_device_id}")

        conn_info = await self._paas_facade.resolve_ws_conn_info(
            paas_device_id=paas_device_id,
            port=port,
            path=path,
            ws_conn_mode=ws_conn_mode,
        )
        conn_info.device_id = paas_device_id

        logger.info(
            f"Dispatched WS connection: ws_url={conn_info.ws_url}, "
            f"target={conn_info.target}"
        )

        return conn_info

    async def _dispatch_for_specific_device(
        self,
        bot_uuid: str,
        device_uuid: str,
        tenant: str,
        port: int,
        path: str,
        ws_conn_mode: str | None = None,
    ) -> WsConnectionInfo:
        """Resolve WS connection info for a specific device UUID.

        Validates:
        1. Bot exists
        2. Device exists and is associated with the bot
        3. Device is in ACTIVE status

        Raises:
            BotNotFoundError: Bot not found
            NoDevicesFoundError: Device not found or not associated with bot
            NoActiveDevicesError: Device is not in ACTIVE status
        """
        env = get_current_env()
        logger.info(
            f"Resolving WS for specific device: bot_uuid={bot_uuid}, "
            f"device_uuid={device_uuid}"
        )

        paas_device_id = await asyncio.to_thread(
            self._get_specific_active_provider, bot_uuid, device_uuid, tenant, env
        )

        logger.info(
            f"Using specific device: device_uuid={device_uuid}, "
            f"paas_device_id={paas_device_id}"
        )

        # 5. Resolve WS connection info via PaaS facade
        conn_info = await self._paas_facade.resolve_ws_conn_info(
            paas_device_id=paas_device_id,
            port=port,
            path=path,
            ws_conn_mode=ws_conn_mode,
        )
        # The provider call can await remote work. Recheck membership and the
        # provider ID after it returns, not only against its earlier snapshot.
        confirmed_provider_id = await asyncio.to_thread(
            self._get_specific_active_provider, bot_uuid, device_uuid, tenant, env
        )
        if confirmed_provider_id != paas_device_id:
            raise NoDevicesFoundError(f"Device {device_uuid} changed provider target")
        conn_info.device_id = paas_device_id
        conn_info.device_uuid = device_uuid

        logger.info(
            f"Dispatched WS connection for specific device: "
            f"device_uuid={device_uuid}, ws_url={conn_info.ws_url}, "
            f"target={conn_info.target}"
        )

        return conn_info

    def _get_specific_active_provider(
        self, bot_uuid: str, device_uuid: str, tenant: str, env: str
    ) -> str:
        # 1. Look up bot
        bot = self._bot_repo.get_active_by_bot_uuid(bot_uuid, tenant, env)
        if not bot or (bot.bot_uuid, bot.tenant, bot.env) != (bot_uuid, tenant, env):
            logger.warning(f"Bot not found: bot_uuid={bot_uuid}, tenant={tenant}")
            raise BotNotFoundError(bot_uuid)

        # 2. List all devices for this bot and find the specific one
        devices = self._device_repo.list_by_bot_id(
            bot_id=bot.id, tenant=tenant, env=env
        )
        matching_devices = [
            d
            for d in devices
            if (d.device_uuid, d.tenant, d.env) == (device_uuid, tenant, env)
        ]
        if len(matching_devices) != 1:
            logger.warning(f"Device {device_uuid} not found for bot {bot_uuid}")
            raise NoDevicesFoundError(
                f"Device {device_uuid} not found for bot {bot_uuid}"
            )
        device = matching_devices[0]

        # 3. Validate device is ACTIVE
        if device.status != "ACTIVE":
            logger.warning(
                f"Device {device_uuid} is not active (status={device.status})"
            )
            raise NoActiveDevicesError(
                f"Device {device_uuid} is not active (status={device.status})"
            )

        # 4. Validate provider_device_id
        paas_device_id = device.provider_device_id
        if not paas_device_id or not paas_device_id.strip():
            raise RuntimeError(f"Device {device_uuid} has no provider_device_id")
        if any(
            # The provider may strip a template suffix before dialing. Treat a
            # shared raw ID as ambiguous rather than dialing it.
            d.device_uuid != device_uuid
            and d.provider_device_id
            and d.provider_device_id.split("@", 1)[0] == paas_device_id.split("@", 1)[0]
            for d in devices
        ):
            raise NoDevicesFoundError(f"Device {device_uuid} shares a provider target")

        return paas_device_id
