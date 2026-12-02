"""Aggregate Agent Coding work items across a user's reachable Bots.

The HTTP adapters own authentication and wire parsing. This service owns the
product invariant: enumerate owner/collaborator Coding Bots, select only the
current online publication for service Bots, fan out to each Relay with bounded
process and request concurrency, normalize session rows, apply fallback filters
for old/new Relay versions, and never let one bad Bot fail one snapshot.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from time import monotonic
from typing import Any, AsyncIterator

from injector import inject

from agentclaw.community.core.aicoding.work_item_bots import (
    WorkItemsBotLister,
    WorkItemsBotTarget,
)
from agentclaw.community.core.aicoding.work_items_models import (
    SessionSource,
    WorkItem,
    WorkItemRuntimeTarget,
    WorkItemBotStatus,
    WorkItemsData,
    WorkItemsFilters,
)
from agentclaw.community.core.aicoding.work_items_service_protocol import (
    AICodingWorkItemsServiceProtocol,
)
from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError,
    DeviceContext,
    DeviceNotBoundError,
    UnknownProviderError,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
    DeviceAdapterTransport,
)

_SESSIONS_PATH = "/api/aicoding/sessions"
_WORK_ITEMS_TIMEOUT = 5.0
_DEFAULT_SCAN_LIMIT = 50
_WORK_ITEMS_FANOUT_CONCURRENCY = 24
_ENGINE_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]*")
_SAFE_ERROR_MESSAGES = {
    "RESOLVE_ERROR": "Engine binding could not be resolved",
    "ENGINE_MALFORMED_RESPONSE": "Engine session list returned an invalid response",
    "ENGINE_HTTP_404": "Engine session list endpoint not found",
    "ENGINE_TIMEOUT": "Engine session list timed out",
    "ENGINE_SESSION_LIST_FAILED": "Engine session list failed",
}
_SERVICE_BOT_TYPE = "service"

logger = get_logger()


class WorkItemsProcessInflightLimiter:
    """Bounded process-level executor slots shared by all work-items requests.

    A per-request semaphore alone lets N simultaneous users each run 24 probes.
    This process-wide gate keeps resolver/transport executor slots bounded.
    Per-process configuration is intentionally absent in this first step so the
    rollback is one constant; a later rollout can replace the constant through
    the DI composition root without changing this service's contract.
    """

    def __init__(self, limit: int = _WORK_ITEMS_FANOUT_CONCURRENCY) -> None:
        self._semaphore = asyncio.Semaphore(limit)

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._semaphore:
            yield


class _ProbeResult:
    def __init__(
        self,
        summary_status: WorkItemBotStatus,
        items: list[WorkItem],
        error_code: str | None = None,
        error_message: str | None = None,
        *,
        queue_ms: float = 0.0,
        resolve_ms: float = 0.0,
        transport_ms: float = 0.0,
        provider: str | None = None,
    ) -> None:
        self.summary_status = summary_status
        self.items = items
        self.error_code = error_code
        self.error_message = error_message
        self.queue_ms = queue_ms
        self.resolve_ms = resolve_ms
        self.transport_ms = transport_ms
        self.provider = provider


class AICodingWorkItemsService(AICodingWorkItemsServiceProtocol):
    """Shared fan-out implementation for the internal and OpenAPI adapters."""

    @inject
    def __init__(
        self,
        bot_lister: WorkItemsBotLister,
        resolver: DeviceContextResolver,
        transport: DeviceAdapterTransport,
        process_inflight_limiter: WorkItemsProcessInflightLimiter,
    ) -> None:
        self._bot_lister = bot_lister
        self._resolver = resolver
        self._transport = transport
        self._process_inflight_limiter = process_inflight_limiter

    async def get_work_items(
        self,
        *,
        current_user_id: str,
        source_filter: list[str] | None,
        since_ms: int | None,
        run_status_filter: list[str] | None,
        scan_limit: int | None,
    ) -> WorkItemsData:
        """Return one filtered work-items snapshot for ``current_user_id``."""
        request_id = uuid.uuid4().hex
        total_started = monotonic()

        enumerate_started = monotonic()
        targets = await asyncio.to_thread(
            self._bot_lister.enumerate_bot_targets, current_user_id
        )
        enumerate_ms = (monotonic() - enumerate_started) * 1000

        publish_started = monotonic()
        targets = await asyncio.to_thread(
            self._bot_lister.select_online_targets, targets
        )
        publish_select_ms = (monotonic() - publish_started) * 1000

        relay_params = _relay_params(
            current_user_id=current_user_id,
            scan_limit=_DEFAULT_SCAN_LIMIT if scan_limit is None else scan_limit,
            source_filter=source_filter,
            since_ms=since_ms,
            run_status_filter=run_status_filter,
        )
        semaphore = asyncio.Semaphore(_WORK_ITEMS_FANOUT_CONCURRENCY)

        async def probe(target: WorkItemsBotTarget) -> _ProbeResult:
            queue_started = monotonic()
            async with semaphore:
                async with self._process_inflight_limiter.slot():
                    queue_ms = (monotonic() - queue_started) * 1000
                    return await self._probe_bot(
                        target,
                        current_user_id,
                        relay_params,
                        queue_ms=queue_ms,
                    )

        probes = await asyncio.gather(*(probe(target) for target in targets))

        merge_started = monotonic()
        items: list[WorkItem] = []
        for probe in probes:
            items.extend(probe.items)
        items = _filter_work_items(items, source_filter, since_ms, run_status_filter)
        items.sort(
            key=lambda item: (
                -item.updated_at_ms,
                item.bot_id,
                item.owner_id,
                item.session_key,
            )
        )

        counts = Counter((item.bot_id, item.owner_id) for item in items)
        bot_summaries = [
            _bot_summary(target, probe, counts)
            for target, probe in zip(targets, probes, strict=True)
        ]
        merge_ms = (monotonic() - merge_started) * 1000

        resolved_scan_limit = _DEFAULT_SCAN_LIMIT if scan_limit is None else scan_limit
        result = WorkItemsData(
            items=items,
            bots=bot_summaries,
            partial=any(summary.status == "error" for summary in bot_summaries),
            scan_limit=resolved_scan_limit,
            filters=WorkItemsFilters(
                source=source_filter,  # type: ignore[arg-type]
                since_ms=since_ms,
                run_status=run_status_filter,
            ),
        )
        _log_timing(
            request_id=request_id,
            targets=targets,
            probes=probes,
            enumerate_ms=enumerate_ms,
            publish_select_ms=publish_select_ms,
            merge_ms=merge_ms,
            total_ms=(monotonic() - total_started) * 1000,
        )
        return result

    async def _probe_bot(
        self,
        target: WorkItemsBotTarget,
        current_user_id: str,
        params: dict[str, Any],
        *,
        queue_ms: float,
    ) -> _ProbeResult:
        if target.bot_type == _SERVICE_BOT_TYPE:
            if target.online_target is None:
                return _ProbeResult(
                    "unavailable",
                    [],
                    "NO_ONLINE_RELEASE",
                    "No available online release",
                    queue_ms=queue_ms,
                )

        queue_started = monotonic()
        try:
            ctx = await asyncio.to_thread(self._resolve_context, target)
            resolve_ms = (monotonic() - queue_started) * 1000
        except DeviceNotBoundError:
            if target.bot_type == _SERVICE_BOT_TYPE:
                return _ProbeResult(
                    "unavailable",
                    [],
                    "ONLINE_RUNTIME_UNAVAILABLE",
                    "Online runtime is unavailable",
                    queue_ms=queue_ms,
                )
            return _ProbeResult("unavailable", [], queue_ms=queue_ms)
        except ConnInfoBuildError:
            if target.bot_type == _SERVICE_BOT_TYPE:
                return _ProbeResult(
                    "unavailable",
                    [],
                    "ONLINE_RUNTIME_UNAVAILABLE",
                    "Online runtime is unavailable",
                    queue_ms=queue_ms,
                )
            logger.warning(
                "[work_items] resolve failed bot=%s owner=%s error_type=%s",
                target.bot_id,
                target.owner_id,
                ConnInfoBuildError.__name__,
            )
            return _ProbeResult(
                "error",
                [],
                "RESOLVE_ERROR",
                _safe_error_message("RESOLVE_ERROR"),
                queue_ms=queue_ms,
            )
        except (UnknownProviderError, BotLookupAmbiguousError) as exc:
            logger.warning(
                "[work_items] resolve failed bot=%s owner=%s error_type=%s",
                target.bot_id,
                target.owner_id,
                type(exc).__name__,
            )
            return _ProbeResult(
                "error",
                [],
                "RESOLVE_ERROR",
                _safe_error_message("RESOLVE_ERROR"),
                queue_ms=queue_ms,
            )

        transport_started = monotonic()
        try:
            result = await self._transport.invoke(
                ctx.conn_info,
                "GET",
                _SESSIONS_PATH,
                params=params,
                timeout=_WORK_ITEMS_TIMEOUT,
            )
            transport_ms = (monotonic() - transport_started) * 1000
            if not isinstance(result, dict):
                logger.warning(
                    "[work_items] malformed response bot=%s owner=%s",
                    target.bot_id,
                    target.owner_id,
                )
                return _ProbeResult(
                    "error",
                    [],
                    "ENGINE_MALFORMED_RESPONSE",
                    _safe_error_message("ENGINE_MALFORMED_RESPONSE"),
                    queue_ms=queue_ms,
                    resolve_ms=resolve_ms,
                    provider=ctx.provider,
                )

            success = result.get("success") is True
            data = result.get("data", [])
            if success and ("data" not in result or not isinstance(data, list)):
                logger.warning(
                    "[work_items] malformed data bot=%s owner=%s",
                    target.bot_id,
                    target.owner_id,
                )
                return _ProbeResult(
                    "error",
                    [],
                    "ENGINE_MALFORMED_RESPONSE",
                    _safe_error_message("ENGINE_MALFORMED_RESPONSE"),
                    queue_ms=queue_ms,
                    resolve_ms=resolve_ms,
                    provider=ctx.provider,
                )
            if not success:
                message = str(
                    result.get("message")
                    or result.get("error")
                    or "Engine session list failed"
                )
                code, separator, _ = message.partition(":")
                candidate = (code if separator else message).strip()
                error_code = (
                    candidate
                    if _ENGINE_ERROR_CODE.fullmatch(candidate)
                    else "ENGINE_SESSION_LIST_FAILED"
                )
                logger.warning(
                    "[work_items] relay returned failure bot=%s owner=%s code=%s",
                    target.bot_id,
                    target.owner_id,
                    error_code,
                )
                return _ProbeResult(
                    "error",
                    [],
                    error_code,
                    _safe_error_message(error_code),
                    queue_ms=queue_ms,
                    resolve_ms=resolve_ms,
                    provider=ctx.provider,
                )
            projected = [_map_work_item(target, current_user_id, session) for session in data]
            return _ProbeResult(
                "ok",
                [session for session in projected if session is not None],
                queue_ms=queue_ms,
                resolve_ms=resolve_ms,
                transport_ms=transport_ms,
                provider=ctx.provider,
            )
        except DeviceAdapterEndpointNotFoundError:
            logger.warning(
                "[work_items] endpoint not found bot=%s owner=%s error_type=%s",
                target.bot_id,
                target.owner_id,
                DeviceAdapterEndpointNotFoundError.__name__,
            )
            return _ProbeResult(
                "error",
                [],
                "ENGINE_HTTP_404",
                _safe_error_message("ENGINE_HTTP_404"),
                queue_ms=queue_ms,
                resolve_ms=resolve_ms,
                provider=ctx.provider,
            )
        except DeviceAdapterHTTPStatusError as exc:
            logger.warning(
                "[work_items] HTTP %s from relay bot=%s owner=%s",
                exc.status_code,
                target.bot_id,
                target.owner_id,
            )
            return _ProbeResult(
                "error",
                [],
                f"ENGINE_HTTP_{exc.status_code}",
                _safe_error_message(f"ENGINE_HTTP_{exc.status_code}"),
                queue_ms=queue_ms,
                resolve_ms=resolve_ms,
                provider=ctx.provider,
            )
        except DeviceAdapterTimeoutError:
            logger.warning(
                "[work_items] timeout from relay bot=%s owner=%s",
                target.bot_id,
                target.owner_id,
            )
            return _ProbeResult(
                "error",
                [],
                "ENGINE_TIMEOUT",
                _safe_error_message("ENGINE_TIMEOUT"),
                queue_ms=queue_ms,
                resolve_ms=resolve_ms,
                provider=ctx.provider,
            )
        except Exception:
            logger.warning(
                "[work_items] probe failed bot=%s owner=%s",
                target.bot_id,
                target.owner_id,
            )
            return _ProbeResult(
                "error",
                [],
                "ENGINE_SESSION_LIST_FAILED",
                _safe_error_message("ENGINE_SESSION_LIST_FAILED"),
                queue_ms=queue_ms,
                resolve_ms=resolve_ms,
                provider=ctx.provider,
            )

    def _resolve_context(self, target: WorkItemsBotTarget) -> DeviceContext:
        if target.bot_type == _SERVICE_BOT_TYPE:
            online = target.online_target
            if online is None:
                raise DeviceNotBoundError("service bot has no online target")
            return self._resolver.resolve_for_binding_invoke(
                online.binding_id,
                target.owner_id,
                bot_id=target.bot_id,
            )
        if target.draft_binding_id > 0:
            return self._resolver.resolve_for_binding_invoke(
                target.draft_binding_id,
                target.owner_id,
                bot_id=target.bot_id,
            )
        return self._resolver.resolve_for_bot(target.bot_id, target.owner_id)


def _relay_params(
    *,
    current_user_id: str,
    scan_limit: int,
    source_filter: list[str] | None,
    since_ms: int | None,
    run_status_filter: list[str] | None,
) -> dict[str, Any]:
    # ``user_id`` is the source-classification viewer. Relay does not send it
    # to the underlying session store as a storage filter; it uses it to
    # classify ``source=mine/others/collab`` before pagination, and the caller
    # can still enumerate sessions from other users as well.
    params: dict[str, Any] = {
        "user_id": current_user_id,
        "session_kind": "user",
        "limit": scan_limit,
        "offset": 0,
    }
    if source_filter is not None:
        params["source"] = ",".join(source_filter)
    if since_ms is not None:
        params["since_ms"] = since_ms
    if run_status_filter is not None:
        params["run_status"] = ",".join(run_status_filter)
    return params


def _bot_summary(
    target: WorkItemsBotTarget,
    probe: _ProbeResult,
    counts: Counter[tuple[str, str]],
) -> Any:
    from agentclaw.community.core.aicoding.work_items_models import (
        WorkItemBotSummary,
    )

    return WorkItemBotSummary(
        bot_id=target.bot_id,
        bot_name=target.bot_name,
        owner_id=target.owner_id,
        count=counts[(target.bot_id, target.owner_id)],
        status=probe.summary_status,
        error_code=probe.error_code,
        error_message=probe.error_message,
    )


def _map_work_item(
    target: WorkItemsBotTarget,
    current_user_id: str,
    session: dict[str, Any],
) -> WorkItem | None:
    if not isinstance(session, dict):
        return None
    session_key = str(session.get("id") or session.get("sessionKey") or "")
    if not session_key:
        return None
    updated_at = str(
        session.get("gmt_modified")
        or session.get("updatedAt")
        or session.get("updated_at")
        or ""
    )
    if target.bot_type == _SERVICE_BOT_TYPE:
        if target.online_target is None:
            return None
        runtime_target = WorkItemRuntimeTarget(
            kind="service",
            stage="online",
            publish_id=target.online_target.publish_id,
        )
    else:
        runtime_target = WorkItemRuntimeTarget(kind="personal", stage="draft")
    return WorkItem(
        bot_id=target.bot_id,
        bot_name=target.bot_name,
        owner_id=target.owner_id,
        session_key=session_key,
        session_user_id=_optional_text(session.get("user_id")),
        title=_optional_text(session.get("title")) or session_key,
        source=_session_source(session_key, current_user_id),
        run_status=str(session.get("run_status") or ""),
        updated_at=updated_at,
        updated_at_ms=_timestamp_ms(updated_at),
        cwd=_optional_text(session.get("cwd")),
        model=_optional_text(session.get("model")),
        message_count=_message_count(session.get("message_count")),
        runtime_target=runtime_target,
    )


def _filter_work_items(
    items: list[WorkItem],
    sources: list[str] | None,
    since_ms: int | None,
    run_statuses: list[str] | None,
) -> list[WorkItem]:
    result: dict[tuple[str, str, str], WorkItem] = {}
    for item in items:
        if not item.run_status or item.run_status == "idle":
            continue
        if sources is not None and item.source not in sources:
            continue
        if since_ms is not None and item.updated_at_ms < since_ms:
            continue
        if run_statuses is not None and not _run_status_matches(
            item.run_status, run_statuses
        ):
            continue
        key = (item.bot_id, item.owner_id, item.session_key)
        current = result.get(key)
        if current is None or item.updated_at_ms >= current.updated_at_ms:
            result[key] = item
    return list(result.values())


def _run_status_matches(run_status: str, expected: list[str]) -> bool:
    if "non_idle" in expected:
        return bool(run_status) and run_status != "idle"
    return run_status in expected


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _message_count(value: Any) -> int | None:
    """Pass through only explicit Relay counts; absence and invalid stay null."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    return None


def _session_source(session_key: str, current_user_id: str) -> SessionSource:
    if session_key.endswith(":agent:member-task"):
        return "collab"
    if session_key.startswith("bcs-cli:"):
        return "others"

    creator = _session_creator(session_key)
    if creator is not None and not _same_user_id(creator, current_user_id):
        return "others"
    return "mine"


def _session_creator(session_key: str) -> str | None:
    if session_key.startswith("user:"):
        creator = session_key.removeprefix("user:").split(":", 1)[0]
        return creator or None
    parts = session_key.split(":")
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] in {"user", "direct"} and parts[index + 1]:
            return parts[index + 1]
    return None


def _same_user_id(left: str, right: str) -> bool:
    left_value = left.strip().lower()
    right_value = right.strip().lower()
    if not left_value or not right_value:
        return False
    if left_value.isdigit() and right_value.isdigit():
        left_value = left_value.lstrip("0") or "0"
        right_value = right_value.lstrip("0") or "0"
    return left_value == right_value


def _timestamp_ms(raw: str) -> int:
    value = raw.strip()
    if not value:
        return 0
    if value.endswith("Z"):
        numeric = value[:-1]
        if numeric.isdigit():
            return int(numeric)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _safe_error_message(error_code: str) -> str:
    if error_code.startswith("ENGINE_HTTP_"):
        status_code = error_code.removeprefix("ENGINE_HTTP_")
        if status_code.isdigit():
            return f"Engine session list returned HTTP {status_code}"
    return _SAFE_ERROR_MESSAGES.get(error_code, "Engine session list failed")


def _log_timing(
    *,
    request_id: str,
    targets: list[WorkItemsBotTarget],
    probes: list[_ProbeResult],
    enumerate_ms: float,
    publish_select_ms: float,
    merge_ms: float,
    total_ms: float,
) -> None:
    status_counts = Counter(probe.summary_status for probe in probes)
    provider_counts = Counter(probe.provider for probe in probes if probe.provider)
    logger.info(
        "[work_items] request_id=%s bots=%d items=%d status_counts=%s "
        "provider_counts=%s enumerate_ms=%.0f publish_select_ms=%.0f "
        "queue_ms=%.0f resolve_ms=%.0f transport_ms=%.0f merge_ms=%.0f "
        "not_started=%d timeouts=%d total_ms=%.0f",
        request_id,
        len(targets),
        sum(len(probe.items) for probe in probes),
        dict(status_counts),
        dict(provider_counts),
        enumerate_ms,
        publish_select_ms,
        sum(probe.queue_ms for probe in probes),
        sum(probe.resolve_ms for probe in probes),
        sum(probe.transport_ms for probe in probes),
        merge_ms,
        0,
        sum(probe.error_code == "ENGINE_TIMEOUT" for probe in probes),
        total_ms,
    )


__all__ = [
    "AICodingWorkItemsService",
    "WorkItemsProcessInflightLimiter",
]
