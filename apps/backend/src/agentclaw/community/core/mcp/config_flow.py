"""Request-agnostic MCP unified-config read/write orchestration.

Both API surfaces need the same multi-step config write — validate the values
and headers, confirm the server exists *before* any database write, persist the
row keeping the old one for rollback, push to every device under the identity,
and roll back if that push fails. This module owns that sequence so the internal
``/api/mcp`` router and the public ``/openapi/v1/bots/mcp`` router call one
implementation instead of each carrying a copy — the pattern
``core/bot_management/create_flow.py`` established for bot creation.

The functions here are FastAPI-free: they take the resolved caller identity plus
the already-injected services, return a :class:`UnifiedConfig` whose ``api_key``
is **already masked**, and **raise** the ``core/mcp/errors.py`` domain errors for
each surface to map onto its own response shape.

The write result is shaped to match the internal surface's historical write
response (which does not echo ``headers`` and reports the request's own values),
so the extraction is behavior-preserving; the public surface re-reads via
:func:`read_unified_config` for a response consistent with a subsequent GET.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agentclaw.community.core.bot_config_surface.coords import BotConfigCoords
from agentclaw.community.core.mcp.errors import (
    McpConfigValueError,
    McpHeadersInvalidError,
    McpMarketUnavailableError,
    McpServerNotFoundError,
    McpSyncFailedError,
)
from agentclaw.community.core.skill_center.errors import (
    SkillRuntimeNameConflictError,
    SkillSetControlPlaneConflictError,
    SkillSetControlPlaneLockUnavailableError,
)
from agentclaw.community.core.mcp.presentation import mask_api_key

_VALID_ENDPOINT_ENVS = ("PROD", "PRE")
_VALID_TRANSPORT_PROTOCOLS = ("SSE", "STREAMABLE_HTTP")


@dataclass(frozen=True)
class UnifiedConfig:
    """A caller's unified config for one MCP server, ready to serialize.

    ``api_key`` is already masked — no caller can reach the raw key through this
    object. ``sync_results`` is populated only by :func:`write_unified_config`
    (the raw per-bot push outcomes); reads leave it ``None``.
    """

    server_code: str
    api_key: str | None
    endpoint_env: str | None
    transport_protocol: str | None
    headers: dict[str, str] | None
    has_config: bool
    # Whether a stored row exists at all — distinct from ``has_config`` (a row
    # can exist while carrying no api_key/headers/transport). The internal GET
    # message ("Config retrieved" vs "No config found") keys off this, not
    # ``has_config``. Always ``True`` for a write result.
    exists: bool = field(default=True)
    sync_results: list[dict[str, Any]] | None = field(default=None)
    sync_summary: dict[str, int] | None = field(default=None)


def mcp_coords_from_record(bot_id: str, owner_id: str) -> BotConfigCoords:
    """Where the ``mcp`` category writes, for a bot that exists.

    The caller's own identity is both entity id and (staff) entity type for a
    config push, mirroring the internal route's defaults and how the bots slice
    threads ``entity_id=owner_id``. The public router spelled this as a private
    ``_ENTITY_TYPE`` constant; it is a function here so the table can name it
    and manifest apply can call it.

    ``engine_type`` is ``None`` — MCP configuration is per account and per
    server, with no engine dimension.
    """
    return BotConfigCoords(
        bot_id=bot_id,
        owner_id=owner_id,
        entity_type="staff",
        entity_id=owner_id,
        engine_type=None,
    )


def mcp_coords_from_spec(bot_id: str, owner_id: str) -> BotConfigCoords:
    """The same address, for a bot that does not exist yet.

    No caller until W13 (#1696).
    """
    return mcp_coords_from_record(bot_id, owner_id)


def _validate_endpoint_env(endpoint_env: str | None) -> None:
    """Reject an endpoint env outside the accepted set. ``None`` = leave unchanged."""
    if endpoint_env is not None and endpoint_env not in _VALID_ENDPOINT_ENVS:
        raise McpConfigValueError("endpoint_env must be PROD or PRE")


def _normalize_transport_protocol(transport_protocol: str | None) -> str | None:
    """Upper-case and validate the transport protocol. ``None`` = leave unchanged.

    Upper-casing matches the internal route, which normalized before validating;
    it is idempotent, so the public surface's already-strict value is unaffected.
    """
    if transport_protocol is None:
        return None
    normalized = transport_protocol.upper()
    if normalized not in _VALID_TRANSPORT_PROTOCOLS:
        raise McpConfigValueError("transport_protocol must be SSE or STREAMABLE_HTTP")
    return normalized


def read_unified_config(
    *, user_id: str, server_code: str, config_service: Any
) -> UnifiedConfig:
    """Read a caller's unified config for one server (never raises for "absent").

    A server the caller has never configured returns a :class:`UnifiedConfig`
    with ``has_config`` false and the defaults (``endpoint_env="PROD"``, empty
    headers) — not an error — so "no config" is distinguishable from a failure.
    """
    config = config_service.get_user_unified_config(user_id, server_code)
    if not config:
        return UnifiedConfig(
            server_code=server_code,
            api_key=None,
            endpoint_env="PROD",
            transport_protocol=None,
            headers={},
            has_config=False,
            exists=False,
        )
    api_key = config.get("api_key")
    return UnifiedConfig(
        server_code=server_code,
        api_key=mask_api_key(api_key),
        endpoint_env=config.get("endpoint_env", "PROD"),
        transport_protocol=config.get("transport_protocol"),
        headers=config.get("headers", {}),
        has_config=bool(
            api_key or config.get("headers") or config.get("transport_protocol")
        ),
    )


async def write_unified_config(
    *,
    user_id: str,
    server_code: str,
    entity_id: str,
    entity_type: str,
    api_key: str | None,
    headers: dict[str, str] | None,
    endpoint_env: str | None,
    transport_protocol: str | None,
    config_service: Any,
    market_service: Any,
    sync_service: Any,
) -> UnifiedConfig:
    """Persist a caller's config and push it to their devices, atomically.

    Order is load-bearing and preserved from the internal route:

    1. Validate the values (``endpoint_env`` / ``transport_protocol``).
    2. Validate headers when present — this call also confirms the server exists,
       so a missing server with headers present surfaces as an invalid-headers
       error (pre-existing quirk, kept).
    3. Confirm the server exists via the marketplace, **before** any write, so a
       bad server code never touches the database.
    4. Write the row, keeping the previous config for rollback.
    5. Best-effort push only to the effective consumers identified during
       validation, and collect their outcomes.
    6. Keep the write when individual Bot delivery fails: the stored user
       config is desired state and a later runtime projection can converge it.
       Only a batch-level failure (for example, Bot enumeration unavailable)
       rolls the write back and raises.

    Returns a write-shaped :class:`UnifiedConfig`: ``headers`` is ``None`` (the
    write response has never echoed them) and the value fields reflect the
    request, mirroring the internal surface. ``sync_results`` carries the raw
    per-bot outcomes for the internal response to map.
    """
    _validate_endpoint_env(endpoint_env)
    normalized_tp = _normalize_transport_protocol(transport_protocol)

    if headers is not None:
        validation = config_service.validate_headers_for_mcp(server_code, headers)
        if not validation["valid"]:
            raise McpHeadersInvalidError(validation["error"])

    mcp_data = market_service.get_mcp_detail(server_code)
    if not mcp_data:
        raise McpServerNotFoundError(server_code)

    candidate = config_service.validate_user_config_update(
        user_id=user_id,
        server_code=server_code,
        api_key=api_key,
        headers=headers,
        endpoint_env=endpoint_env,
        transport_protocol=normalized_tp,
        entity_id=entity_id,
        entity_type=entity_type,
    )
    if not candidate["valid"]:
        if candidate.get("kind") == "center_unavailable":
            raise McpMarketUnavailableError(candidate["error"])
        raise McpConfigValueError(candidate["error"])

    # ``validate_user_config_update`` is the canonical runtime-equivalent
    # control-plane read. Reuse its answer rather than enumerating every Bot
    # and probing each device merely to discover that it does not consume this
    # MCP. ``None`` retains compatibility with an out-of-tree implementation
    # of the config service until it adopts the enriched result.
    affected_bot_ids = candidate.get("affected_bot_ids")
    affected_bot_owners = candidate.get("affected_bot_owners")

    old_config = config_service.update_user_unified_config(
        user_id=user_id,
        server_code=server_code,
        api_key=api_key,
        headers=headers,
        endpoint_env=endpoint_env,
        transport_protocol=normalized_tp,
    )

    def _roll_back() -> None:
        config_service.rollback_unified_config(
            user_id=user_id,
            server_code=server_code,
            old_config=old_config,
        )

    try:
        result = await sync_service.sync_mcp_detail_to_all_bots(
            user_id=user_id,
            server_code=server_code,
            mcp_data=mcp_data,
            entity_id=entity_id,
            entity_type=entity_type,
            api_key=api_key,
            custom_headers=headers,
            endpoint_env=endpoint_env,
            transport_protocol=normalized_tp,
            target_bot_ids=affected_bot_ids,
            target_bot_owners=affected_bot_owners,
        )
    except (
        SkillSetControlPlaneConflictError,
        SkillSetControlPlaneLockUnavailableError,
        SkillRuntimeNameConflictError,
    ):
        # SkillSet control-plane conflicts keep their own app-layer wire
        # decision; wrapping them as McpSyncFailedError below would turn a
        # reason code clients already parse into an opaque 500. This is still
        # a batch-level failure, so the stored write rolls back like any
        # other exception from the fan-out.
        _roll_back()
        raise
    except Exception as exc:
        # Per-Bot delivery errors are converted to sync_results by the batch
        # service. An exception here is therefore a batch-level failure (or a
        # programming/dependency fault), for which rollback remains the safe
        # answer.
        _roll_back()
        raise McpSyncFailedError(str(exc)) from exc

    if not result["success"]:
        _roll_back()
        # Preserve the internal surface's exact 500 detail: the literal fallback
        # and ``.get(key, default)`` semantics (default only when the key is
        # absent). The public surface maps this error to a fixed message and
        # never reads str(exc), so carrying the internal text here costs it
        # nothing. The real sync service always sets a non-empty ``error`` on
        # failure, so the fallback is defense-in-depth.
        raise McpSyncFailedError(
            result.get("error", "Failed to sync to all devices")
        )

    return UnifiedConfig(
        server_code=server_code,
        api_key=mask_api_key(api_key),
        endpoint_env=endpoint_env,
        transport_protocol=normalized_tp,
        headers=None,  # write path has never echoed headers — read path does
        has_config=bool(api_key or headers or transport_protocol),
        sync_results=result.get("sync_results"),
        sync_summary=result.get("sync_summary"),
    )


def list_marketplace_servers(
    *,
    page: int,
    page_size: int,
    keyword: str | None,
    network_types: tuple[str, ...],
    market_service: Any,
    server_codes: list[str] | None = None,
    platform_server_codes: list[str] | None = None,
    run_modes: list[str] | None = None,
    statuses: list[str] | None = None,
    transport_protocols: list[str] | None = None,
    host_platforms: list[str] | None = None,
    owners: list[str] | None = None,
    categories: list[str] | None = None,
    tenants: list[str] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """List marketplace servers, raising on an upstream failure.

    A marketplace call that reports ``success: False`` is an upstream problem —
    :class:`McpMarketUnavailableError`, not an empty page.
    """
    result = market_service.get_mcp_list(
        page_num=page,
        page_size=page_size,
        search_key=keyword,
        server_codes=server_codes,
        platform_server_codes=platform_server_codes,
        run_modes=run_modes,
        statuses=statuses,
        transport_protocols=transport_protocols,
        host_platforms=host_platforms,
        owners=owners,
        network_types=list(network_types),
        categories=categories,
        tenants=tenants,
        tags=tags,
    )
    if not result.get("success"):
        raise McpMarketUnavailableError(result.get("message") or "marketplace error")
    return result


def list_marketplace_tenants(
    *,
    market_service: Any,
    tenant_code: str | None = None,
    arch_domain_code: str | None = None,
) -> dict[str, Any]:
    """List MCP tenants, raising :class:`McpMarketUnavailableError` on failure."""
    result = market_service.get_tenant_list(
        tenant_code=tenant_code,
        arch_domain_code=arch_domain_code,
    )
    if not result.get("success"):
        raise McpMarketUnavailableError(result.get("message") or "marketplace error")
    return result
