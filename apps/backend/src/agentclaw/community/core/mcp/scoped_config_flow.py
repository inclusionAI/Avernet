"""Request-agnostic read/write flow for scoped MCP Header and URL rules."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from injector import inject
from agentclaw.community.log import get_logger
from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError

from agentclaw.community.core.bot_management.addressing import ResolvedBotContext
from agentclaw.community.core.skill_center.capability_projection_reconcile import (
    CapabilityProjectionCompetitionProtocol,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ProjectionScope,
    RuntimeProjectionResult,
    RuntimeProjectionStatus,
)

from agentclaw.community.core.mcp.mcp_config_service_protocol import MCPConfigServiceProtocol
from agentclaw.community.core.mcp.mcp_market_service_protocol import MCPMarketServiceProtocol
from agentclaw.community.core.mcp.mcp_sync_service_protocol import (
    MCP_CONFIG_FANOUT_LIMIT,
    MCPSyncServiceProtocol,
)
from agentclaw.community.core.mcp.effective_mcp_state_reader_protocol import (
    EffectiveMCPStateReaderProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotMCPConfigRepositoryProtocol,
    BotRepository,
)
from agentclaw.community.core.repository.protocols.bot.mcp import (
    ScopedMCPConfigRepositoryProtocol,
)

from agentclaw.community.core.mcp.config_flow import (
    _normalize_transport_protocol,
    _validate_endpoint_env,
)
from agentclaw.community.core.mcp.errors import (
    McpConfigValueError,
    McpMarketUnavailableError,
    McpServerNotFoundError,
)
from agentclaw.community.core.mcp.scoped_config_contract import (
    BotMCPConfigPatch,
    BotMCPConfigUpdate,
    HeaderGroup,
    MCPScopedConfigServiceProtocol,
    ScopedMCPConfig,
    URLRule,
)


logger = get_logger()


def read_scoped_config(
    *,
    user_id: str,
    server_code: str,
    config_service: MCPConfigServiceProtocol,
    bot_config_repo: BotMCPConfigRepositoryProtocol,
    bot_repo: BotRepository,
) -> ScopedMCPConfig:
    """Return only explicitly stored rules, not inherited Bot copies."""
    stored_default = config_service.get_user_unified_config(user_id, server_code) or {}
    user_headers = stored_default.get("headers") or {}
    params = [
        HeaderGroup(key=key, value=value, bots=())
        for key, value in sorted(user_headers.items(), key=lambda item: item[0].lower())
    ]

    owned_ids = {str(bot_id) for bot_id in bot_repo.list_live_bot_ids_by_owner(user_id)}
    bot_configs = bot_config_repo.list_by_owner_and_server_code(
        owner_id=user_id, server_code=server_code
    )
    grouped: dict[tuple[str, str], list[str]] = {}
    for bot_id in sorted(owned_ids & bot_configs.keys()):
        for key, value in (bot_configs[bot_id].get("headers") or {}).items():
            grouped.setdefault((key, value), []).append(bot_id)
    params.extend(
        HeaderGroup(key=key, value=value, bots=tuple(bot_ids))
        for (key, value), bot_ids in sorted(
            grouped.items(), key=lambda item: (item[0][0].lower(), item[0][1])
        )
    )
    url_rules: list[URLRule] = []
    user_url = stored_default.get("url")
    if isinstance(user_url, str) and user_url:
        url_rules.append(URLRule(url=user_url, bots=()))
    grouped_urls: dict[str, list[str]] = {}
    for bot_id in sorted(owned_ids & bot_configs.keys()):
        bot_url = bot_configs[bot_id].get("url")
        if isinstance(bot_url, str) and bot_url:
            grouped_urls.setdefault(bot_url, []).append(bot_id)
    url_rules.extend(
        URLRule(url=url, bots=tuple(bot_ids))
        for url, bot_ids in sorted(grouped_urls.items())
    )
    return ScopedMCPConfig(
        server_code=server_code,
        endpoint_env=stored_default.get("endpoint_env") or "PROD",
        transport_protocol=stored_default.get("transport_protocol"),
        params=tuple(params),
        url_rules=tuple(url_rules),
    )


def _compile_groups(
    params: tuple[HeaderGroup, ...], owned_ids: set[str]
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    user_headers: dict[str, str] = {}
    bot_headers: dict[str, dict[str, str]] = {}
    user_names: set[str] = set()
    bot_names: dict[str, set[str]] = {}
    for group in params:
        name = group.key.strip()
        if not name or len(name) > 256 or len(group.value) > 2000:
            raise McpConfigValueError("Invalid MCP Header name or value")
        lowered = name.lower()
        if not group.bots:
            if lowered in user_names:
                raise McpConfigValueError(f"Duplicate user Header: {name}")
            user_names.add(lowered)
            user_headers[name] = group.value
            continue
        if len(set(group.bots)) != len(group.bots):
            raise McpConfigValueError(f"Duplicate Bot in Header group: {name}")
        for bot_id in group.bots:
            if bot_id not in owned_ids:
                raise McpConfigValueError(f"Bot is not owned by caller: {bot_id}")
            names = bot_names.setdefault(bot_id, set())
            if lowered in names:
                raise McpConfigValueError(f"Overlapping Bot Header: {name}")
            names.add(lowered)
            bot_headers.setdefault(bot_id, {})[name] = group.value
    return user_headers, bot_headers


def _compile_url_rules(
    rules: tuple[URLRule, ...], owned_ids: set[str]
) -> tuple[str | None, dict[str, str]]:
    user_url: str | None = None
    bot_urls: dict[str, str] = {}
    for rule in rules:
        url = rule.url
        try:
            parsed = urlsplit(url)
            valid = (
                url == url.strip()
                and not any(char.isspace() or ord(char) < 32 for char in url)
                and parsed.scheme.lower() in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.port != 0
            )
        except ValueError:
            valid = False
        if not valid:
            raise McpConfigValueError("Invalid MCP URL: expected an HTTP(S) address")
        if not rule.bots:
            if user_url is not None:
                raise McpConfigValueError("Duplicate user-default MCP URL")
            user_url = url
            continue
        if len(set(rule.bots)) != len(rule.bots):
            raise McpConfigValueError("Duplicate Bot in MCP URL rule")
        for bot_id in rule.bots:
            if bot_id not in owned_ids:
                raise McpConfigValueError(f"Bot is not owned by caller: {bot_id}")
            if bot_id in bot_urls:
                raise McpConfigValueError(f"Overlapping Bot MCP URL: {bot_id}")
            bot_urls[bot_id] = url
    return user_url, bot_urls


def _validate_center_selection(
    detail: dict[str, Any], endpoint_env: str, protocol: str | None
) -> None:
    endpoints = detail.get("endpoints") or []
    if isinstance(endpoints, str):
        try:
            endpoints = json.loads(endpoints)
        except json.JSONDecodeError as exc:
            raise McpConfigValueError("MCP Center endpoints are invalid") from exc
    if not isinstance(endpoints, list) or not any(
        isinstance(endpoint, dict)
        and endpoint.get("env") == endpoint_env
        and endpoint.get("networkType") in {"OFFICE", "INTERNET", "INTRANET"}
        and (
            protocol is None or endpoint.get("transportProtocol") == protocol
        )
        for endpoint in endpoints
    ):
        raise McpConfigValueError(
            f"MCP has no {endpoint_env}/{protocol or 'default'} Center endpoint"
        )


def _projection_summary(results: tuple[dict[str, Any], ...]) -> dict[str, int]:
    return {
        "affected_bot_count": len(results),
        "synced_count": sum(1 for item in results if item.get("synced")),
        "offline_count": sum(1 for item in results if item.get("reason") == "设备离线"),
        "runtime_drift_count": sum(
            1 for item in results if item.get("reason") == "RUNTIME_DRIFT"
        ),
        "failed_count": sum(
            1 for item in results
            if not item.get("synced") and item.get("reason") != "设备离线"
        ),
    }


async def write_scoped_config(
    *,
    user_id: str,
    server_code: str,
    endpoint_env: str,
    transport_protocol: str | None,
    params: tuple[HeaderGroup, ...],
    url_rules: tuple[URLRule, ...] | None = None,
    config_service: MCPConfigServiceProtocol,
    bot_config_repo: BotMCPConfigRepositoryProtocol,
    bot_repo: BotRepository,
    command_repo: ScopedMCPConfigRepositoryProtocol,
    market_service: MCPMarketServiceProtocol,
    sync_service: MCPSyncServiceProtocol,
    capability_reader: EffectiveMCPStateReaderProtocol,
    capability_projection: CapabilityProjectionCompetitionProtocol | None = None,
) -> ScopedMCPConfig:
    """Validate, atomically persist, then best-effort project one snapshot."""
    _validate_endpoint_env(endpoint_env)
    normalized_protocol = _normalize_transport_protocol(transport_protocol)
    try:
        detail = market_service.get_mcp_detail(server_code)
    except Exception as exc:
        raise McpMarketUnavailableError("MCP Center unavailable") from exc
    if not detail:
        raise McpServerNotFoundError(server_code)
    if (detail.get("runMode") or detail.get("run_mode")) == "LOCAL":
        raise McpConfigValueError("LOCAL MCP does not accept remote Headers")
    _validate_center_selection(detail, endpoint_env, normalized_protocol)

    owned_ids = {str(bot_id) for bot_id in bot_repo.list_live_bot_ids_by_owner(user_id)}
    user_headers, bot_headers = _compile_groups(params, owned_ids)
    user_url, bot_urls = (
        _compile_url_rules(url_rules, owned_ids)
        if url_rules is not None
        else (None, None)
    )
    header_validation = config_service.validate_scoped_headers(
        server_code=server_code,
        entries=tuple((group.key.strip(), group.value) for group in params),
    )
    if not header_validation["valid"]:
        raise McpConfigValueError(header_validation["error"])
    existing_user = config_service.get_user_unified_config(user_id, server_code) or {}
    candidate_user = {
        **existing_user,
        "headers": user_headers,
        "endpoint_env": endpoint_env,
        "transport_protocol": normalized_protocol,
    }
    if bot_urls is not None:
        if user_url is None:
            candidate_user.pop("url", None)
        else:
            candidate_user["url"] = user_url
    existing_bots = bot_config_repo.list_by_owner_and_server_code(
        owner_id=user_id, server_code=server_code
    )
    consumers: list[str] = []
    for bot_id in sorted(owned_ids):
        bot = bot_repo.get_by_id_and_owner(bot_id, user_id)
        if bot is None:
            continue
        candidate_bot = dict(existing_bots.get(bot_id) or {})
        if bot_headers.get(bot_id):
            candidate_bot["headers"] = bot_headers[bot_id]
        else:
            candidate_bot.pop("headers", None)
        if bot_urls is not None:
            if bot_id in bot_urls:
                candidate_bot["url"] = bot_urls[bot_id]
            else:
                candidate_bot.pop("url", None)
        is_consumer = server_code in capability_reader.effective_mcp_server_codes(
            bot_id=bot_id, owner_id=user_id, bot=bot
        )
        if is_consumer or bot_id in bot_headers or (
            bot_urls is not None and bot_id in bot_urls
        ):
            validation = config_service.validate_effective_scoped_config(
                server_code=server_code,
                detail=detail,
                bot_config=candidate_bot,
                user_config=candidate_user,
                engine_type=bot.get("active_engine") or bot.get("engine"),
            )
            if not validation["valid"]:
                raise McpConfigValueError(f"Bot {bot_id}: {validation['error']}")
        if is_consumer:
            consumers.append(bot_id)

    projection_options = (
        {} if capability_projection is None
        else {"select_consumers": True}
    )
    applicable = command_repo.replace(
        user_id=user_id,
        server_code=server_code,
        headers=user_headers,
        bot_headers=bot_headers,
        owned_bot_ids=owned_ids,
        endpoint_env=endpoint_env,
        transport_protocol=normalized_protocol,
        user_url=user_url,
        bot_urls=bot_urls,
        **projection_options,
    )

    selected: dict[str, str] = {}
    if capability_projection is not None:
        selected = {bot_id: applicable[bot_id] for bot_id in consumers if bot_id in applicable}
        consumers = []
    sync_results: tuple[dict[str, Any], ...] = ()
    sync_summary = _projection_summary(sync_results)
    if consumers:
        try:
            projection = await sync_service.sync_mcp_detail_to_all_bots(
                user_id=user_id,
                server_code=server_code,
                mcp_data=detail,
                entity_id=user_id,
                entity_type="staff",
                target_bot_ids=consumers,
                target_bot_owners={bot_id: user_id for bot_id in consumers},
            )
            sync_results = tuple(projection.get("sync_results") or ())
            if not projection.get("success") and not sync_results:
                sync_results = tuple(
                    {"bot_id": bot_id, "synced": False, "reason": "BATCH_FAILED"}
                    for bot_id in consumers
                )
            sync_summary = projection.get("sync_summary") or _projection_summary(sync_results)
        except Exception as exc:
            sync_results = tuple(
                {"bot_id": bot_id, "synced": False, "error": type(exc).__name__}
                for bot_id in consumers
            )
            sync_summary = _projection_summary(sync_results)

    if selected and capability_projection is not None:
        scope = ProjectionScope(mcp=True, updated_mcp=frozenset({server_code}))

        legacy_results: dict[str, dict[str, Any]] = {}

        async def deliver(bot_id: str) -> RuntimeProjectionResult:
            delivery = await sync_service.sync_mcp_detail_to_all_bots(
                user_id=user_id, server_code=server_code, mcp_data=detail,
                entity_id=user_id, entity_type="staff",
                target_bot_ids=[bot_id], target_bot_owners={bot_id: user_id},
            )
            items = delivery.get("sync_results") or ()
            if items:
                legacy_results[bot_id] = items[0]
            if items and items[0].get("synced"):
                return RuntimeProjectionResult.converged()
            return RuntimeProjectionResult.pending(
                code="MCP_PROJECTION_FAILED", reason="MCP device delivery failed",
            )

        slots = asyncio.Semaphore(MCP_CONFIG_FANOUT_LIMIT)

        async def project_one(bot_id: str, entity_id: str) -> dict[str, Any]:
            async with slots:
                try:
                    projection = await capability_projection.project_competing_change(
                        bot_id=bot_id, owner_id=user_id, entity_id=entity_id,
                        scope=scope, retired_mappings=(), legacy=partial(deliver, bot_id),
                    )
                    synced = projection.status is RuntimeProjectionStatus.CONVERGED
                except SkillSetControlPlaneConflictError as exc:
                    logger.warning("[MCPConfig] projection conflict bot_id=%s code=%s", bot_id, exc.detail)
                    item = {"bot_id": bot_id, "synced": False, "reason": exc.detail}
                    if exc.conflict_context is not None:
                        item["conflict_context"] = exc.conflict_context.to_dict()
                    return item
                except Exception:
                    synced = False
                if bot_id in legacy_results:
                    return legacy_results[bot_id]
                item = {"bot_id": bot_id, "synced": synced}
                if not synced:
                    item["reason"] = "MCP_PROJECTION_FAILED"
                return item

        sync_results = tuple(await asyncio.gather(
            *(project_one(bot_id, selected[bot_id]) for bot_id in sorted(selected)),
        ))
        sync_summary = _projection_summary(sync_results)

    saved = read_scoped_config(
        user_id=user_id,
        server_code=server_code,
        config_service=config_service,
        bot_config_repo=bot_config_repo,
        bot_repo=bot_repo,
    )
    return ScopedMCPConfig(
        server_code=saved.server_code,
        endpoint_env=saved.endpoint_env,
        transport_protocol=saved.transport_protocol,
        params=saved.params,
        url_rules=saved.url_rules,
        sync_results=sync_results,
        sync_summary=sync_summary,
    )


class MCPScopedConfigService(MCPScopedConfigServiceProtocol):
    """One typed, transport-independent entry point for both HTTP adapters."""

    @inject
    def __init__(
        self,
        config_service: MCPConfigServiceProtocol,
        bot_config_repo: BotMCPConfigRepositoryProtocol,
        bot_repo: BotRepository,
        command_repo: ScopedMCPConfigRepositoryProtocol,
        market_service: MCPMarketServiceProtocol,
        sync_service: MCPSyncServiceProtocol,
        capability_reader: EffectiveMCPStateReaderProtocol,
        capability_projection: CapabilityProjectionCompetitionProtocol | None = None,
    ) -> None:
        self._config_service = config_service
        self._bot_config_repo = bot_config_repo
        self._bot_repo = bot_repo
        self._command_repo = command_repo
        self._market_service = market_service
        self._sync_service = sync_service
        self._capability_reader = capability_reader
        self._capability_projection = capability_projection

    def read(self, *, user_id: str, server_code: str) -> ScopedMCPConfig:
        return read_scoped_config(
            user_id=user_id,
            server_code=server_code,
            config_service=self._config_service,
            bot_config_repo=self._bot_config_repo,
            bot_repo=self._bot_repo,
        )

    async def replace(
        self,
        *,
        user_id: str,
        server_code: str,
        endpoint_env: str,
        transport_protocol: str | None,
        params: tuple[HeaderGroup, ...],
        url_rules: tuple[URLRule, ...] | None = None,
    ) -> ScopedMCPConfig:
        return await write_scoped_config(
            user_id=user_id,
            server_code=server_code,
            endpoint_env=endpoint_env,
            transport_protocol=transport_protocol,
            params=params,
            url_rules=url_rules,
            config_service=self._config_service,
            bot_config_repo=self._bot_config_repo,
            bot_repo=self._bot_repo,
            command_repo=self._command_repo,
            market_service=self._market_service,
            sync_service=self._sync_service,
            capability_reader=self._capability_reader,
            capability_projection=self._capability_projection,
        )


    def read_bot(
        self, *, bot: ResolvedBotContext, server_code: str
    ) -> dict[str, Any]:
        return self._bot_config_repo.get_by_bot_and_server_code(
            bot_id=bot.bot_id, owner_id=bot.entity_id, server_code=server_code,
        ) or {}

    async def patch_bot(
        self, *, bot: ResolvedBotContext, server_code: str, patch: BotMCPConfigPatch
    ) -> BotMCPConfigUpdate:
        headers = {}
        names = set()
        for key, value in patch.get("headers", {}).items():
            name = key.strip()
            if name.lower() in names:
                raise McpConfigValueError("Duplicate MCP Header name")
            names.add(name.lower())
            headers[name] = value
        if headers:
            validation = self._config_service.validate_scoped_headers(
                server_code=server_code,
                entries=tuple(headers.items()),
            )
            if not validation["valid"]:
                raise McpConfigValueError("Invalid or platform-managed MCP Header")
            patch = {**patch, "headers": headers}
        url = patch.get("url")
        if url is not None:
            _compile_url_rules((URLRule(url=url, bots=()),), set())

        setting_override = url is not None or any(value is not None for value in headers.values())
        detail = None
        if setting_override:
            # Validate known LOCAL servers before setting a remote override.
            # Missing catalog entries can still accept an explicit URL.
            try:
                detail = await asyncio.to_thread(self._market_service.get_mcp_detail, server_code)
            except Exception:
                raise McpMarketUnavailableError("MCP Center unavailable") from None
            if detail and (detail.get("runMode") or detail.get("run_mode")) == "LOCAL":
                raise McpConfigValueError("LOCAL MCP does not accept remote configuration")

        config, changed = await asyncio.to_thread(
            self._command_repo.patch_bot,
            bot_pk=bot.bot_pk, bot_id=bot.bot_id, entity_id=bot.entity_id,
            current_owner_id=bot.current_owner_id, server_code=server_code, patch=patch,
        )
        try:
            effective = await asyncio.to_thread(
                self._capability_reader.effective_mcp_server_codes,
                bot_id=bot.bot_id, owner_id=bot.current_owner_id, bot=bot.bot,
            )
            if server_code not in effective:
                return BotMCPConfigUpdate(config, changed, "SKIPPED", "MCP_NOT_EFFECTIVE")

            async def legacy_delivery() -> RuntimeProjectionResult:
                current_detail = detail
                if not setting_override:
                    current_detail = await asyncio.to_thread(self._market_service.get_mcp_detail, server_code)
                delivery = await self._sync_service.sync_mcp_details_for_bot(
                    user_id=bot.current_owner_id,
                    entity_id=bot.entity_id,
                    bot_id=bot.bot_id,
                    mcp_entries=[current_detail or {"serverCode": server_code}],
                    engine_type=bot.bot.get("active_engine") or bot.bot.get("engine"),
                    config_target=bot,
                )
                if delivery.get("success"):
                    return RuntimeProjectionResult.converged()
                return RuntimeProjectionResult.pending(
                    code="MCP_PROJECTION_FAILED", reason="MCP device delivery failed",
                )

            if self._capability_projection is None:
                projection = await legacy_delivery()
            else:
                projection = await self._capability_projection.project_competing_change(
                    bot_id=bot.bot_id, owner_id=bot.current_owner_id, entity_id=bot.entity_id,
                    scope=ProjectionScope(mcp=True, updated_mcp=frozenset({server_code})),
                    retired_mappings=(), legacy=legacy_delivery,
                )
            if projection.status is RuntimeProjectionStatus.CONVERGED:
                return BotMCPConfigUpdate(config, changed, "CONVERGED")
        except SkillSetControlPlaneConflictError as exc:
            logger.warning("[MCPConfig] projection conflict bot_id=%s code=%s", bot.bot_id, exc.detail)
            return BotMCPConfigUpdate(config, changed, "DEGRADED", exc.detail, exc.conflict_context)
        except Exception as exc:
            # The write is durable; log the exception type without connection data.
            logger.warning("[MCPConfig] projection failed bot_id=%s error_type=%s", bot.bot_id, type(exc).__name__)
        return BotMCPConfigUpdate(config, changed, "DEGRADED", "MCP_PROJECTION_FAILED")
