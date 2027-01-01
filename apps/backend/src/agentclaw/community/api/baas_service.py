"""Service API Protocol for BaaS bot lifecycle + ws_info lookup.

The public surface adapters depend on. ``BaasService`` is a plain core
service (``core/service_bot/services/baas_service.py``) over a swappable
``HttpClient[baas]`` transport — not a plugin — so this contract lives in
the ``api/`` layer alongside the other Service API Protocols, and the
concrete service conforms to it structurally (verified by
``tests/architecture/test_service_api_conformance.py``).

Signatures are kept verbatim against the concrete ``BaasService``. The
dataclass / exception types (``BotWsConnectionInfoResponse``,
``HttpConnectionInfo`` …) stay defined in the core module; this Protocol
imports them so there's exactly one source of truth.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Literal, Optional, Protocol, runtime_checkable

from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    BotWsConnectionInfoResponse,
    HttpConnectionInfo,
)
from agentclaw.community.core.service_bot.types import PublishStage

# Neutral device DTO — the ``update_device_outbound_rule`` signature type.
# Vendor-agnostic (kernel), so this Protocol loads in any environment.
from agentclaw.community.kernel.device_dto import OutBoundOperationRule


if TYPE_CHECKING:
    from agentclaw.community.core.devices.repository.record import DeviceBindingRecord


@runtime_checkable
class BaasServiceProtocol(Protocol):
    """BaaS-layer service: bot publish / restart / destroy / inspection."""

    def get_device_template(self, template_uuid: str) -> Dict[str, Any]:
        """Return tenant-scoped template data; callers own readiness decisions."""
        ...

    def resolve_token_outbound_device_id(
        self, binding: DeviceBindingRecord | None, *, device_uuid: str | None = None,
    ) -> str:
        """Resolve an authorized ACTIVE binding to a validated token append target.

        device_provider=baas uses a unique current device lookup (3s timeout);
        arca uses device_props.sandbox_id directly, retaining its ASCII numeric
        @template suffix and requiring ARCA-SANDBOX-. No template lookup occurs.
        BaasOutboundTargetError.reason is binding_unavailable,
        unsupported_provider, target_not_found, target_ambiguous or invalid_target.
        With a device_uuid, require an exact ACTIVE BaaS replica of this binding
        or matching device_uuid metadata on the ACTIVE direct ARCA binding.
        Query transport errors propagate unchanged.
        """
        ...

    def post_bots_api(
        self,
        path: str,
        payload: Dict[str, Any],
        action: str,
    ) -> Dict[str, Any]:
        """POST to a BaaS bot endpoint, validate code, return ``data``."""
        ...

    def create_bot(
        self,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        device_count: int = 1,
        migration_path: Optional[str] = None,
        agent_pass_token: str = "",
        mount_path: Optional[str] = None,
        machine_id: Optional[str] = None,
        template_uuid: Optional[str] = None,
        stage: str = PublishStage.ONLINE.value,
        version: str = "1",
        ext_info: Optional[Dict[str, Any]] = None,
        extra_envs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create a BaaS bot. Returns ``{bot_uuid, publish_id}``."""
        ...

    def destroy_bot(
        self,
        bot_uuid: str,
        operator: str,
        request_id: str,
    ) -> Dict[str, Any]:
        """Destroy a BaaS bot. Returns the destroy workflow info."""
        ...

    def restart_bot(
        self,
        bot_uuid: str,
        operator: str,
        request_id: str,
        agent_code: str = "",
    ) -> Dict[str, Any]:
        """Restart a BaaS bot. Returns the restart workflow info."""
        ...

    def open_folder_bot(
        self,
        bot_uuid: str,
        folder_path: str | None = None,
    ) -> dict[str, Any]:
        """Open a bot's working folder on the device side."""
        ...

    def exec_command_on_bot(
        self,
        *,
        bot_uuid: str,
        cmd: str,
        env: dict[str, str] | None = None,
        timeout_seconds: int = 30,
    ) -> dict[str, Any]:
        """Execute a shell command inside a BaaS bot container."""
        ...

    def retry_failed_publish_devices(
        self, publish_id: int, *, operator: str, max_manual_retries: int = 3,
    ) -> Dict[str, Any]:
        """Retry failed devices of the existing workflow; preserve partial outcomes."""
        ...

    def get_publish_progress(
        self,
        publish_id: int,
        include_devices: bool = False,
    ) -> Dict[str, Any]:
        """Query publish progress for a workflow id."""
        ...

    def read_arca_probe_status(
        self, sandbox_id: str, *, timeout: float, info_only: bool = False,
    ) -> Literal["unreachable", "starting", "ready", "auth", "route_or_tenant", "unknown"]:
        """Return bounded physical provider evidence for this exact ARCA route.

        A present sandbox is normally probed via a read-only loopback request.
        With info_only, a running sandbox alone leaves readiness unknown.
        Generic proxy and platform failures never prove physical loss.
        """
        ...

    def get_bot(
        self,
        bot_uuid: str,
    ) -> Dict[str, Any]:
        """Query BaaS bot detail / status; return fallback released status on 404.

        A 404 yields the honored ``{"status": "RELEASED"}`` fallback. A gateway
        / BaaS 5xx (incl. an HTML-from-gateway 502 burst) and any
        ``httpx`` transport failure (connect / read timeout / DNS) raise a
        retryable ``BaasTransientServiceError`` logged at WARNING with no raw
        body, symmetric with :meth:`get_ws_info` / :meth:`get_http_info`. A
        non-404 4xx keeps the sanitized ``BaasServiceError``. ``except
        BaasServiceError`` callers keep working — ``BaasTransientServiceError``
        is a subclass.
        """
        ...

    def get_ws_info(
        self,
        bind_id: int,
        port: int = 20003,
        path: str = "/api/openclaw/ws",
        tenant: str = "",
        device_affinity: Optional[str] = None,
        device_uuid: Optional[str] = None,
        ws_conn_mode: Optional[str] = None,
    ) -> BotWsConnectionInfoResponse:
        """Resolve WebSocket / proxypass info for a device binding.

        ``path`` carries its own leading slash. BaaS appends it to the routing
        target verbatim — ``build_proxypass_url`` is
        ``f"{scheme}://{host}/proxypass/{target}{path}"`` — so a value without
        one yields ``…@0:20003api/openclaw/ws``, a URL no socket can open.

        ``device_uuid`` (optional) locks a specific instance in a multi-instance
        service bot; omitted → BaaS auto-selects an active instance.

        Raises ``BaasNoActiveDevicesError`` for trusted structured device-offline
        responses, ``BaasTransientServiceError`` for transport/5xx failures, and
        ``BaasServiceError`` for other service failures.
        """
        ...

    def get_http_info(
        self,
        *,
        bind_id: int,
        port: int,
        path: str = "",
        tenant: Optional[str] = None,
        device_affinity: Optional[str] = None,
        device_uuid: Optional[str] = None,
        ws_conn_mode: Optional[str] = None,
        timeout: float = 5.0,
    ) -> HttpConnectionInfo:
        """Resolve HTTP container info for a device binding.

        Counterpart of :meth:`get_ws_info` for HTTP-direct callers (plugin
        FS/Sync/MCPSync/HealthProbe). plan-01; BaaS endpoint commit 9d4622c1e.

        ``device_uuid`` (optional) locks a specific instance in a multi-instance
        service bot — symmetric with :meth:`get_ws_info`. Propagated as the
        ``device_uuid`` query param of BaaS ``/http-info``.

        ``ws_conn_mode`` (optional) connection mode override (e.g. ``"relay"``
        for agentclawproxy-based relay). Passed through to BaaS /http-info.
        """
        ...

    def list_bots(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status: str | None = None,
    ) -> tuple[int, list[dict]]:
        """List bots for the tenant. Returns ``(total, items)``."""
        ...

    def get_bind_id(
        self,
        bot_id: str,
        owner_id: str,
        bot_type: str,
        publish_status: Optional[str] = None,
    ) -> Optional[int]:
        """Resolve the device binding id for a bot at a publish status."""
        ...

    def approve_publish(
        self,
        publish_id: int,
        operator: str,
        request_id: str,
        comment: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Approve the current stage of a publish workflow."""
        ...

    def get_device_by_uuid(self, device_uuid: str) -> dict[str, Any]:
        """Query BaaS device info by device uuid."""
        ...

    def list_devices_by_bot_uuid(
        self,
        bot_uuid: str,
        tenant: str = "",
        *,
        timeout: float = 30.0,
    ) -> list[dict[str, Any]]:
        """List BaaS devices under a logical bot uuid."""
        ...

    def restart_devices(
        self,
        bot_uuid: str,
        device_uuids: list[str],
        *,
        operator: str,
        tenant: str = "",
    ) -> dict[str, Any]:
        """Restart specific devices (POST /bots/{uuid}/update-devices); returns publish_id."""
        ...

    def upgrade_bot(
        self,
        bot_uuid: str,
        bot: Dict[str, Any],
        owner_id: str,
        request_id: str,
        migration_path: str,
        device_count: int = 1,
        stage: str = PublishStage.ONLINE.value,
        version: str = "1",
    ) -> Dict[str, Any]:
        """Upgrade an existing BaaS bot (POST /bots/{uuid}/update)."""
        ...

    def update_device_outbound_rule(
        self, paas_device_id: str, outbound_rule: OutBoundOperationRule,
        *, mode: Literal["append", "replace"] = "append",
    ) -> bool:
        """Upsert outbound rules; Teclaw global rules explicitly use replace."""
        ...

    def update_teclaw_outbound_rule_by_bot_uuid(
        self,
        bot_uuid: str,
        *,
        agent_pass_token: str = "",
    ) -> list[dict[str, Any]] | None:
        """按 BaaS bot_uuid 更新 Teclaw PaaS 设备的出站规则。

        ``None`` = 当前 provider 无出站改写(无需下发);``[]`` = 设备尚未就绪
        (调用方应重试);非空 = 全部设备写入成功。
        """
        ...

    def get_bot_start_progress(
        self,
        bot_uuid: str,
        tenant: str = "",
        device_affinity: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Query bot device startup progress from BaaS.

        Calls GET /api/v1/bots/{bot_uuid}/start-progress.
        """
        ...


__all__ = [
    "BaasNoActiveDevicesError",
    "BaasServiceError",
    "BaasServiceProtocol",
    "BaasTransientServiceError",
]
