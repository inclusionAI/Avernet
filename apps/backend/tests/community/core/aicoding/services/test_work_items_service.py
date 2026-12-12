"""Core behavior tests for the cross-Bot AICoding work-items snapshot."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.aicoding.services.work_items_service import (
    AICodingWorkItemsService,
    WorkItemsProcessInflightLimiter,
)
from agentclaw.community.core.aicoding.work_item_bots import (
    WorkItemsBotTarget,
    WorkItemsOnlineTarget,
)
from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterTransport,
)

_TARGET_1 = WorkItemsBotTarget("bot-1", "Bot 1", "owner-1")
_TARGET_2 = WorkItemsBotTarget("bot-2", "Bot 2", "owner-2")
_SESSION_PATH = "/api/aicoding/sessions"


def _target(bot_id: str = "bot-1", owner_id: str = "owner-1") -> WorkItemsBotTarget:
    return WorkItemsBotTarget(bot_id, f"Bot {bot_id}", owner_id)


def _service(
    *, targets: list[WorkItemsBotTarget] | None = None, contexts: list[object]
) -> tuple[AICodingWorkItemsService, MagicMock, MagicMock]:
    lister = MagicMock()
    lister.enumerate_bot_targets.return_value = targets or []
    lister.select_online_targets.side_effect = lambda selected: selected
    resolver = MagicMock(spec=DeviceContextResolver)
    if isinstance(contexts, list) and len(contexts) != 1:
        resolver.resolve_for_bot.side_effect = contexts
    else:
        context = contexts[0] if isinstance(contexts, list) else contexts
        resolver.resolve_for_bot.return_value = context
    transport = MagicMock(spec=DeviceAdapterTransport)
    transport.invoke = AsyncMock()
    limiter = WorkItemsProcessInflightLimiter(24)
    return (
        AICodingWorkItemsService(lister, resolver, transport, limiter),  # type: ignore[arg-type]
        resolver,
        transport,
    )


def _context(
    conn_info: dict[str, str] | None = None, provider: str = "baas"
) -> SimpleNamespace:
    return SimpleNamespace(provider=provider, conn_info=conn_info or {"type": "baas"})


def _session(
    session_key: str, *, run_status: str = "running", extra: dict | None = None
) -> dict:
    return {
        "id": session_key,
        "user_id": "315629",
        "title": "Task",
        "gmt_modified": "1794000000000Z",
        "run_status": run_status,
        "cwd": "/workspace",
        "model": "model-1",
        **(extra or {}),
    }


@pytest.mark.asyncio
async def test_relay_query_uses_user_id_as_the_classification_viewer():
    service, _, transport = _service(
        targets=[_TARGET_1], contexts=[_context({"type": "baas"})]
    )
    transport.invoke.return_value = {"success": True, "data": []}

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=["mine"],
        since_ms=1_794_000_000_000,
        run_status_filter=["non_idle"],
        scan_limit=25,
    )

    assert data.partial is False
    assert transport.invoke.call_args.args[:3] == (
        {"type": "baas"},
        "GET",
        _SESSION_PATH,
    )
    params = transport.invoke.call_args.kwargs["params"]
    assert params == {
        "user_id": "315629",
        "session_kind": "user",
        "limit": 25,
        "offset": 0,
        "source": "mine",
        "since_ms": 1_794_000_000_000,
        "run_status": "non_idle",
    }


@pytest.mark.asyncio
async def test_bot_lookup_ambiguity_is_isolated_to_one_bot():
    service, _, transport = _service(
        targets=[_TARGET_1, _TARGET_2],
        contexts=[
            BotLookupAmbiguousError("ambiguous bot"),
            _context({"type": "baas"}),
        ],
    )
    transport.invoke.return_value = {"success": True, "data": []}

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    assert data.partial is True
    assert [summary.bot_id for summary in data.bots] == ["bot-1", "bot-2"]
    assert data.bots[0].status == "error"
    assert data.bots[0].error_code == "RESOLVE_ERROR"
    assert data.bots[1].status == "ok"


@pytest.mark.parametrize(
    ("bad_response",),
    [
        ({"success": True},),
        ({"success": True, "data": {"id": "not-a-list"}},),
    ],
    ids=["missing-data", "non-list-data"],
)
@pytest.mark.asyncio
async def test_malformed_success_data_is_isolated_to_one_bot(bad_response):
    service, _, transport = _service(
        targets=[_TARGET_1, _TARGET_2],
        contexts=[_context(), _context({"type": "baas", "target": "bot-2"})],
    )
    transport.invoke.side_effect = [
        bad_response,
        {
            "success": True,
            "data": [
                _session(
                    "user:315629:session:s2:agent:bot-2",
                    run_status="awaitingHuman",
                )
            ],
        },
    ]

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    assert data.partial is True
    assert data.bots[0].status == "error"
    assert data.bots[0].error_code == "ENGINE_MALFORMED_RESPONSE"
    assert data.bots[1].status == "ok"
    assert [item.session_key for item in data.items] == [
        "user:315629:session:s2:agent:bot-2"
    ]


@pytest.mark.asyncio
async def test_local_provider_uses_each_resolved_bot_connection():
    local_1 = _context({"type": "local", "port": 31001}, provider="local")
    local_2 = _context({"type": "local", "port": 31002}, provider="local")
    service, _, transport = _service(
        targets=[_TARGET_1, _TARGET_2], contexts=[local_1, local_2]
    )
    transport.invoke.side_effect = [
        {
            "success": True,
            "data": [_session("user:315629:session:s1:agent:bot-1")],
        },
        {
            "success": True,
            "data": [_session("user:315629:session:s2:agent:bot-2")],
        },
    ]

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    assert data.partial is False
    invoked_conn_infos = [call.args[0] for call in transport.invoke.await_args_list]
    assert invoked_conn_infos == [
        {"type": "local", "port": 31001},
        {"type": "local", "port": 31002},
    ]
    assert [summary.status for summary in data.bots] == ["ok", "ok"]
    assert [item.bot_id for item in data.items] == ["bot-1", "bot-2"]


@pytest.mark.asyncio
async def test_work_item_projection_closes_engine_ext_info():
    service, _, transport = _service(
        targets=[_TARGET_1], contexts=[_context({"type": "baas"})]
    )
    transport.invoke.return_value = {
        "success": True,
        "data": [
            _session(
                "user:315629:session:s1:agent:bot-1",
                extra={
                    "ext_info": {
                        "dimaItemId": "internal-item-id",
                        "pullRequestUrl": "https://example.test/private-pr",
                    }
                },
            )
        ],
    }

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    assert len(data.items) == 1
    assert "ext_info" not in data.items[0].model_dump()
    assert data.items[0].source == "mine"
    assert data.items[0].run_status == "running"


@pytest.mark.asyncio
async def test_old_relay_page_before_filter_can_return_an_empty_snapshot():
    """Old Relay truncates before applying the newer filters.

    A page containing only an idle row therefore means the recent scan window
    has no work item; it is not a Bot failure and must not set ``partial``.
    New Relay avoids this window miss by filtering before pagination.
    """
    service, _, transport = _service(
        targets=[_TARGET_1], contexts=[_context({"type": "baas"})]
    )
    transport.invoke.return_value = {
        "success": True,
        "data": [_session("user:315629:session:s1:agent:bot-1", run_status="idle")],
    }

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=["running"],
        scan_limit=1,
    )

    assert data.items == []
    assert data.bots[0].status == "ok"
    assert data.bots[0].count == 0
    assert data.partial is False
    assert data.scan_limit == 1
    assert data.filters.run_status == ["running"]


@pytest.mark.asyncio
async def test_work_items_allow_24_concurrent_probes_without_exceeding_limit():
    targets = [_target(f"bot-{index}") for index in range(49)]
    service, resolver, transport = _service(
        targets=targets, contexts=[_context()]
    )
    full_batch_started = asyncio.Event()
    release = asyncio.Event()
    active = 0
    peak = 0

    async def invoke(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 24:
            full_batch_started.set()
        try:
            await release.wait()
            return {"success": True, "data": []}
        finally:
            active -= 1

    transport.invoke.side_effect = invoke
    task = asyncio.create_task(service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    ))
    try:
        await asyncio.wait_for(full_batch_started.wait(), timeout=2)
        # Let all scheduled probes reach the semaphore while transport is blocked.
        await asyncio.sleep(0)
        assert active == 24
        assert resolver.resolve_for_bot.call_count == 24
        assert transport.invoke.await_count == 24
        release.set()
        data = await asyncio.wait_for(task, timeout=2)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert peak == 24
    assert transport.invoke.await_count == len(targets)
    assert resolver.resolve_for_bot.call_count == len(targets)
    assert len(data.bots) == len(targets)
    assert all(bot.status == "ok" for bot in data.bots)
    assert data.partial is False


@pytest.mark.asyncio
async def test_service_bot_uses_online_binding_and_projects_runtime_target():
    target = WorkItemsBotTarget(
        "service-bot",
        "Service Bot",
        "owner-1",
        bot_pk=101,
        bot_type="service",
        online_target=WorkItemsOnlineTarget(publish_id=77, binding_id=88),
    )
    service, resolver, transport = _service(targets=[target], contexts=[_context()])
    online_context = _context({"binding_id": 88})
    resolver.resolve_for_binding_invoke.return_value = online_context
    transport.invoke.return_value = {
        "success": True,
        "data": [
            _session(
                "user:315629:session:s1:agent:service-bot",
                extra={"message_count": 2},
            )
        ],
    }

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=["mine"],
        since_ms=None,
        run_status_filter=["non_idle"],
        scan_limit=50,
    )

    assert data.partial is False
    assert resolver.resolve_for_bot.call_count == 0
    resolver.resolve_for_binding_invoke.assert_called_once_with(
        88, "owner-1", bot_id="service-bot"
    )
    assert data.items[0].runtime_target.model_dump() == {
        "kind": "service",
        "stage": "online",
        "publish_id": 77,
        "device_uuid": None,
    }
    assert data.items[0].message_count == 2
    assert resolver.resolve_for_bot.call_count == 0


@pytest.mark.asyncio
async def test_service_bot_without_online_release_never_falls_back_to_draft():
    target = WorkItemsBotTarget(
        "service-bot",
        "Service Bot",
        "owner-1",
        bot_pk=101,
        bot_type="service",
        draft_binding_id=87,
    )
    service, resolver, transport = _service(targets=[target], contexts=[_context()])

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    assert data.items == []
    assert data.bots[0].status == "unavailable"
    assert data.bots[0].error_code == "NO_ONLINE_RELEASE"
    assert data.bots[0].error_message == "No available online release"
    assert data.partial is False
    resolver.resolve_for_bot.assert_not_called()
    resolver.resolve_for_binding_invoke.assert_not_called()
    transport.invoke.assert_not_called()


@pytest.mark.asyncio
async def test_service_bot_online_binding_unavailable_is_reported_without_partial():
    target = WorkItemsBotTarget(
        "service-bot",
        "Service Bot",
        "owner-1",
        bot_pk=101,
        bot_type="service",
        online_target=WorkItemsOnlineTarget(publish_id=77, binding_id=88),
    )
    service, resolver, _ = _service(targets=[target], contexts=[_context()])
    from agentclaw.community.core.devices.services.device_context import (
        DeviceNotBoundError,
    )

    resolver.resolve_for_binding_invoke.side_effect = DeviceNotBoundError("not found")

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    assert data.items == []
    assert data.bots[0].status == "unavailable"
    assert data.bots[0].error_code == "ONLINE_RUNTIME_UNAVAILABLE"
    assert data.partial is False


@pytest.mark.asyncio
async def test_message_count_preserves_explicit_zero_and_missing_as_unknown():
    service, _, transport = _service(
        targets=[_TARGET_1], contexts=[_context({"type": "baas"})]
    )
    transport.invoke.return_value = {
        "success": True,
        "data": [
            _session("user:315629:zero:agent:bot-1", extra={"message_count": 0}),
            _session("user:315629:missing:agent:bot-1"),
        ],
    }

    data = await service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    )

    message_counts = {
        item.session_key: item.message_count for item in data.items
    }
    assert message_counts == {
        "user:315629:zero:agent:bot-1": 0,
        "user:315629:missing:agent:bot-1": None,
    }
    assert all(
        item.runtime_target.model_dump() == {
            "kind": "personal",
            "stage": "draft",
            "publish_id": None,
            "device_uuid": None,
        }
        for item in data.items
    )


@pytest.mark.asyncio
async def test_blocking_resolver_does_not_block_the_event_loop():
    service, resolver, transport = _service(targets=[_TARGET_1], contexts=[_context()])
    resolver_ready = threading.Event()
    transport.invoke.return_value = {"success": True, "data": []}

    def resolve(*args, **kwargs):
        resolver_ready.set()
        time.sleep(0.05)
        return _context({"type": "baas"})

    # Service construction already wired a context; replace the Protocol's
    # behavior as an observable slow downstream, not a private service method.
    resolver.resolve_for_bot.side_effect = resolve
    service_task = asyncio.create_task(service.get_work_items(
        current_user_id="315629",
        source_filter=None,
        since_ms=None,
        run_status_filter=None,
        scan_limit=50,
    ))
    try:
        await asyncio.sleep(0.01)
        assert resolver_ready.wait(timeout=0.1)
        await asyncio.sleep(0.01)
        # If resolve stayed on the event loop, the timer above could not have
        # completed while the resolver thread was still running.
        assert not service_task.done()
        data = await asyncio.wait_for(service_task, timeout=1)
    finally:
        if not service_task.done():
            service_task.cancel()
        await asyncio.gather(service_task, return_exceptions=True)

    assert data.partial is False
    assert transport.invoke.await_count == 1


@pytest.mark.asyncio
async def test_process_inflight_limiter_applies_across_requests():
    shared_limiter = WorkItemsProcessInflightLimiter(1)
    first_lister = MagicMock()
    first_lister.enumerate_bot_targets.return_value = [_target("first")]
    first_lister.select_online_targets.side_effect = lambda selected: selected
    second_lister = MagicMock()
    second_lister.enumerate_bot_targets.return_value = [_target("second")]
    second_lister.select_online_targets.side_effect = lambda selected: selected
    resolver = MagicMock(spec=DeviceContextResolver)
    resolver.resolve_for_bot.return_value = _context()
    transport = MagicMock(spec=DeviceAdapterTransport)
    first_release = asyncio.Event()
    downstream_started = 0
    downstream_lock = threading.Lock()

    async def invoke(*args, **kwargs):
        nonlocal downstream_started
        with downstream_lock:
            downstream_started += 1
        await first_release.wait()
        return {"success": True, "data": []}

    transport.invoke = AsyncMock(side_effect=invoke)
    first = AICodingWorkItemsService(
        first_lister, resolver, transport, shared_limiter  # type: ignore[arg-type]
    )
    second = AICodingWorkItemsService(
        second_lister, resolver, transport, shared_limiter  # type: ignore[arg-type]
    )
    kwargs = {
        "current_user_id": "315629",
        "source_filter": None,
        "since_ms": None,
        "run_status_filter": None,
        "scan_limit": 50,
    }
    first_task = asyncio.create_task(first.get_work_items(**kwargs))
    second_task = asyncio.create_task(second.get_work_items(**kwargs))
    try:
        await asyncio.sleep(0.05)
        assert downstream_started == 1
        assert not second_task.done()
        first_release.set()
        first_data, second_data = await asyncio.wait_for(
            asyncio.gather(first_task, second_task), timeout=1
        )
    finally:
        first_release.set()
        for task in (first_task, second_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(first_task, second_task, return_exceptions=True)

    assert downstream_started == 2
    assert first_data.partial is False
    assert second_data.partial is False
