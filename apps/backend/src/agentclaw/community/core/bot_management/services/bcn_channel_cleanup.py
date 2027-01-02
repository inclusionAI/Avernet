"""BCN provider-bot deletion and channel-binding cleanup HTTP transport.

Extracted from ``bcn_service.py`` to keep the facade within the module
line-count cap while preserving exact provider-admin authentication and
error contracts.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Dict

import httpx

from agentclaw.community.core.bot_management.services.bcn_transport_types import (
    BcnRequestError,
    BcnServiceError,
    _get_provider_config,
    bcn_http_error,
)
from agentclaw.community.kernel.bot_manager_sync import DeliveryFailure
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.http_client import HttpClient

if TYPE_CHECKING:
    from agentclaw.community.di.config import BcnConfig

logger = get_logger()


# Matches BCS ``validate_external_id``: 1..=256 ASCII alphanumeric or ``- _ . :``.
_EXTERNAL_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,256}$")


def _is_valid_external_ref(value: str) -> bool:
    return ".." not in value and bool(_EXTERNAL_ID_RE.match(value))


def _resolve_provider_bot_ref(
    teamclaw_bot_uuid: str,
    owner_workno: str,
    provider_bot_ref: str | None,
) -> str:
    if (
        not isinstance(teamclaw_bot_uuid, str)
        or not teamclaw_bot_uuid.strip()
        or teamclaw_bot_uuid != teamclaw_bot_uuid.strip()
    ):
        raise BcnServiceError("Invalid provider_bot_ref")
    prefix = f"{teamclaw_bot_uuid}:"
    if provider_bot_ref is None:
        if (
            not isinstance(owner_workno, str)
            or not owner_workno.strip()
            or owner_workno != owner_workno.strip()
        ):
            raise BcnServiceError("Invalid provider_bot_ref")
        resolved = f"{prefix}{owner_workno}"
    else:
        if (
            not isinstance(provider_bot_ref, str)
            or not provider_bot_ref.strip()
            or provider_bot_ref != provider_bot_ref.strip()
            or not provider_bot_ref.startswith(prefix)
            or not provider_bot_ref[len(prefix) :].strip()
        ):
            raise BcnServiceError("Invalid provider_bot_ref")
        resolved = provider_bot_ref
    if not _is_valid_external_ref(resolved):
        raise BcnServiceError("Invalid provider_bot_ref")
    return resolved


def _parse_json_object(response: Any) -> Dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def delete_provider_bot_request(
    *,
    http: HttpClient,
    config: "BcnConfig",
    timeout: float,
    env: str,
    teamclaw_bot_uuid: str,
    owner_workno: str,
    provider_bot_ref: str | None = None,
) -> Dict[str, Any]:
    """Send ``DELETE /providers/{provider_id}/bots/{provider_bot_ref}``."""
    resolved_ref = _resolve_provider_bot_ref(
        teamclaw_bot_uuid, owner_workno, provider_bot_ref
    )
    provider_cfg = _get_provider_config(env, config)
    if not provider_cfg:
        logger.info(
            "[BcnService.delete_provider_bot] env=%s skipped "
            "(no provider credentials), provider_bot_ref=%s",
            env,
            resolved_ref,
        )
        return {
            "deleted": False,
            "provider_id": "",
            "provider_bot_ref": resolved_ref,
            "skipped": True,
        }

    provider_id = provider_cfg["provider_id"]
    provider_admin_token = provider_cfg["provider_admin_token"]
    path = f"/providers/{provider_id}/bots/{resolved_ref}"
    headers = {"Authorization": f"Bearer {provider_admin_token}"}
    logger.info(
        "[BcnService.delete_provider_bot] DELETE %s provider_bot_ref=%s",
        path,
        resolved_ref,
    )

    try:
        response = http.delete(path, headers=headers, timeout=timeout)
        response.raise_for_status()
        payload = _parse_json_object(response)
        deleted = bool(payload["deleted"]) if "deleted" in payload else True
        logger.info(
            "[BcnService.delete_provider_bot] OK provider_bot_ref=%s deleted=%s",
            resolved_ref,
            deleted,
        )
        return {
            "deleted": deleted,
            "provider_id": provider_id,
            "provider_bot_ref": resolved_ref,
        }
    except httpx.HTTPStatusError as e:
        error_body = e.response.text[:500] if e.response else "No response"
        status = e.response.status_code if e.response else "N/A"
        logger.error(
            "[BcnService.delete_provider_bot] HTTP error: "
            "status=%s body=%s provider_bot_ref=%s",
            status,
            error_body,
            resolved_ref,
        )
        raise bcn_http_error(
            "BCN delete_provider_bot HTTP error",
            e.response.status_code if e.response else None,
        )
    except httpx.TimeoutException as e:
        logger.error(
            "[BcnService.delete_provider_bot] Timeout: %s provider_bot_ref=%s",
            e,
            resolved_ref,
        )
        raise BcnRequestError(
            DeliveryFailure.UNKNOWN,
            "timeout",
            f"BCN delete_provider_bot timeout: {e}",
        )
    except BcnServiceError:
        raise
    except Exception as e:
        logger.error(
            "[BcnService.delete_provider_bot] Unexpected error: %s provider_bot_ref=%s",
            e,
            resolved_ref,
        )
        raise BcnRequestError(
            DeliveryFailure.UNKNOWN,
            "unknown",
            f"BCN delete_provider_bot error: {e}",
        )


def delete_provider_bot_channel_bindings_request(
    *,
    http: HttpClient,
    config: "BcnConfig",
    timeout: float,
    env: str,
    teamclaw_bot_uuid: str,
    owner_workno: str,
    provider_bot_ref: str | None = None,
) -> Dict[str, Any]:
    """Send ``DELETE /providers/{provider_id}/bots/{provider_bot_ref}/channel-bindings``.

    Backward-compatible with older BCS deployments that do not mount this route:
    HTTP 404 returns ``unsupported=True`` without raising.
    """
    resolved_ref = _resolve_provider_bot_ref(
        teamclaw_bot_uuid, owner_workno, provider_bot_ref
    )
    provider_cfg = _get_provider_config(env, config)
    if not provider_cfg:
        logger.info(
            "[BcnService.delete_provider_bot_channel_bindings] env=%s skipped "
            "(no provider credentials), provider_bot_ref=%s",
            env,
            resolved_ref,
        )
        return {
            "deleted_count": 0,
            "provider_id": "",
            "provider_bot_ref": resolved_ref,
            "skipped": True,
        }

    provider_id = provider_cfg["provider_id"]
    provider_admin_token = provider_cfg["provider_admin_token"]
    path = f"/providers/{provider_id}/bots/{resolved_ref}/channel-bindings"
    headers = {"Authorization": f"Bearer {provider_admin_token}"}
    logger.info(
        "[BcnService.delete_provider_bot_channel_bindings] DELETE %s provider_bot_ref=%s",
        path,
        resolved_ref,
    )

    try:
        response = http.delete(path, headers=headers, timeout=timeout)
        response.raise_for_status()
        payload = _parse_json_object(response)
        raw_count = payload.get("deleted_count", 0)
        deleted_count = (
            int(raw_count)
            if isinstance(raw_count, int) and not isinstance(raw_count, bool)
            else 0
        )
        logger.info(
            "[BcnService.delete_provider_bot_channel_bindings] OK "
            "provider_bot_ref=%s deleted_count=%s",
            resolved_ref,
            deleted_count,
        )
        return {
            "deleted_count": deleted_count,
            "provider_id": provider_id,
            "provider_bot_ref": resolved_ref,
        }
    except httpx.HTTPStatusError as e:
        status = e.response.status_code if e.response else None
        if status == 404:
            logger.warning(
                "[BcnService.delete_provider_bot_channel_bindings] "
                "event=bcn_channel_bindings_cleanup_unsupported "
                "status=404 provider_id=%s provider_bot_ref=%s",
                provider_id,
                resolved_ref,
            )
            return {
                "deleted_count": 0,
                "provider_id": provider_id,
                "provider_bot_ref": resolved_ref,
                "unsupported": True,
            }
        error_body = e.response.text[:500] if e.response else "No response"
        logger.error(
            "[BcnService.delete_provider_bot_channel_bindings] HTTP error: "
            "status=%s body=%s provider_bot_ref=%s",
            status if status is not None else "N/A",
            error_body,
            resolved_ref,
        )
        raise bcn_http_error(
            "BCN delete_provider_bot_channel_bindings HTTP error",
            status,
        )
    except httpx.TimeoutException as e:
        logger.error(
            "[BcnService.delete_provider_bot_channel_bindings] Timeout: %s "
            "provider_bot_ref=%s",
            e,
            resolved_ref,
        )
        raise BcnRequestError(
            DeliveryFailure.UNKNOWN,
            "timeout",
            f"BCN delete_provider_bot_channel_bindings timeout: {e}",
        )
    except BcnServiceError:
        raise
    except Exception as e:
        logger.error(
            "[BcnService.delete_provider_bot_channel_bindings] Unexpected error: %s "
            "provider_bot_ref=%s",
            e,
            resolved_ref,
        )
        raise BcnRequestError(
            DeliveryFailure.UNKNOWN,
            "unknown",
            f"BCN delete_provider_bot_channel_bindings error: {e}",
        )
