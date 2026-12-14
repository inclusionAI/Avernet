"""Bot-addressed startup progress, authorized before runtime lookup."""

from typing import Any, Protocol, runtime_checkable

from agentclaw.community.core.bot_inventory.errors import BotInventoryUpstreamError
from agentclaw.community.core.bot_inventory.local_bot_workflow_service_protocol import (
    LocalBotWorkflowServiceProtocol,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasServiceError,
    BaasTransientServiceError,
)

WAITING_DEVICE_STATE = "waiting_device"
WAITING_DAEMON_STATE = "waiting_daemon"

WAITING_DEVICE_MESSAGE = "未启动：等待设备就绪"
WAITING_DAEMON_MESSAGE = "等待中：本地服务尚未就绪"


def waiting_progress(state: str, message: str) -> dict[str, Any]:
    """Synthesize a 0% progress payload for a not-yet-started runtime.

    The BaaS ``BotStartProgressResponse`` keeps ``progress`` required and
    rejects ``None`` on purpose: real progress is owned by the mng daemon.
    AgentClaw only synthesizes this payload for explicit "not ready" upstream
    states, so callers can render 0% + waiting instead of an error.
    """

    return {"progress": "0", "state": state, "message": message}


class StartupProgressPort(Protocol):
    def get_bot_start_progress(
        self, bot_uuid: str, tenant: str = "", device_affinity: str | None = None
    ) -> dict[str, Any]: ...


@runtime_checkable
class LocalProgressServiceProtocol(Protocol):
    def get(
        self, *, bot_id: str, owner_id: str, header_space_id: str | None
    ) -> dict[str, Any]: ...


class LocalProgressService:
    def __init__(
        self, workflow: LocalBotWorkflowServiceProtocol, provider: StartupProgressPort
    ):
        self._workflow = workflow
        self._provider = provider

    def get(
        self, *, bot_id: str, owner_id: str, header_space_id: str | None
    ) -> dict[str, Any]:
        bot = self._workflow.get_bot(
            bot_id=bot_id, owner_id=owner_id, header_space_id=header_space_id
        )
        device_id = bot.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            return waiting_progress(WAITING_DEVICE_STATE, WAITING_DEVICE_MESSAGE)
        try:
            return self._provider.get_bot_start_progress(
                bot_uuid=device_id, device_affinity=owner_id
            )
        except (BaasNoDevicesFoundError, BaasNoActiveDevicesError):
            return waiting_progress(WAITING_DEVICE_STATE, WAITING_DEVICE_MESSAGE)
        except BaasTransientServiceError:
            return waiting_progress(WAITING_DAEMON_STATE, WAITING_DAEMON_MESSAGE)
        except BaasServiceError as exc:
            raise BotInventoryUpstreamError(
                "desktop startup progress unavailable"
            ) from exc
