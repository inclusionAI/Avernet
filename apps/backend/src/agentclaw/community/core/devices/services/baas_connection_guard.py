"""Connection guard and BaaS error classification helpers for BaasDeviceService."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn

from agentclaw.community.core.devices.errors import (
    DeviceNotFoundError,
    DeviceServiceError,
    DeviceUnavailableError,
    InvalidDeviceStatusError,
)
from agentclaw.community.core.devices.models import DeviceBindingStatus, OperatorContext
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.log import get_logger
from agentclaw.community.utils import env_utils

if TYPE_CHECKING:
    from agentclaw.community.core.service_bot.services.baas_service import BaasService

logger = get_logger()


def _normalize_binding_env(raw_env: object) -> str | None:
    """Normalize a binding record's env label to match ``env_utils.get_current_env``.

    Returns ``None`` when ``raw_env`` is missing, blank, or not a string (for
    legacy records without an environment tag or minimal test doubles).
    """
    if not isinstance(raw_env, str):
        return None
    normalized = raw_env.strip().lower()
    if not normalized:
        return None
    if normalized in {"prod", "gray"}:
        return "prod"
    if normalized in {"pre", "prepub"}:
        return "pre"
    if normalized in {"stable", "dev"}:
        return "dev"
    return normalized


def validate_binding_env(binding_id: int, record: Any | None) -> None:
    """Validate binding environment isolation before authorization or BaaS lookup."""
    if record is None:
        return

    record_env = _normalize_binding_env(getattr(record, "env", None))
    if record_env is not None:
        current_env = env_utils.get_current_env()
        if record_env != current_env:
            logger.warning(
                "[BaasDeviceService.get_device_connection] Binding env mismatch: "
                "binding_id=%s binding_env=%s current_env=%s",
                binding_id,
                record_env,
                current_env,
            )
            raise DeviceNotFoundError(
                f"binding {binding_id} not found in current environment"
            )


def validate_binding_for_connection(binding_id: int, record: Any | None) -> None:
    """Validate binding environment isolation and lifecycle state before BaaS lookup."""
    if record is None:
        return

    validate_binding_env(binding_id, record)

    if getattr(record, "status", None) == DeviceBindingStatus.RELEASED.value:
        raise InvalidDeviceStatusError("cannot get connection for released device")


def raise_baas_connection_error(
    exc: BaasServiceError,
    *,
    binding_id: int,
    unavailable_error_cls: type[DeviceUnavailableError],
    service_error_cls: type[DeviceServiceError],
) -> NoReturn:
    """Classify BaaS ws-info errors with appropriate log level and domain exception."""
    if isinstance(exc, BaasNoActiveDevicesError):
        raise unavailable_error_cls(f"Failed to get device connection: {exc}") from exc

    if isinstance(exc, BaasNoDevicesFoundError):
        logger.warning(
            "[BaasDeviceService.get_device_connection] No devices found for "
            "binding_id=%s: %s",
            binding_id,
            exc,
        )
        raise unavailable_error_cls(f"Failed to get device connection: {exc}") from exc

    if isinstance(exc, BaasBotNotFoundError):
        logger.warning(
            "[BaasDeviceService.get_device_connection] Bot not found on BaaS for "
            "binding_id=%s: %s",
            binding_id,
            exc,
        )
        raise service_error_cls(f"Failed to get device connection: {exc}") from exc

    if isinstance(exc, BaasTransientServiceError):
        logger.warning(
            "[BaasDeviceService.get_device_connection] Transient BaaS error for "
            "binding_id=%s: %s",
            binding_id,
            exc,
        )
        raise service_error_cls(f"Failed to get device connection: {exc}") from exc

    logger.error("[BaasDeviceService.get_device_connection] BaaS error: %s", exc)
    raise service_error_cls(f"Failed to get device connection: {exc}") from exc


def fetch_baas_ws_info(
    *,
    baas_service: BaasService,
    binding_id: int,
    record: Any | None,
    operator: OperatorContext,
    device_uuid: str | None,
    ws_conn_mode: str | None,
    path: str | None,
    unavailable_error_cls: type[DeviceUnavailableError],
    service_error_cls: type[DeviceServiceError],
) -> Any:
    """Validate binding guards, fetch BaaS ws-info, and classify BaaS errors."""
    validate_binding_for_connection(binding_id, record)

    try:
        return baas_service.get_ws_info(
            bind_id=binding_id,
            device_affinity=operator.staff_id,
            device_uuid=device_uuid,
            ws_conn_mode=ws_conn_mode,
            # Verbatim, leading slash included. BaaS appends this to the
            # routing target with no separator of its own
            # (``build_proxypass_url`` -> ``.../proxypass/{target}{path}``), so
            # stripping the slash published ``...@0:20003api/openclaw/ws`` -- a
            # URL whose handshake cannot reach the engine.
            # Only override when asked; None would blank get_ws_info's default.
            **({"path": path} if path else {}),
        )
    except BaasServiceError as exc:
        raise_baas_connection_error(
            exc,
            binding_id=binding_id,
            unavailable_error_cls=unavailable_error_cls,
            service_error_cls=service_error_cls,
        )
