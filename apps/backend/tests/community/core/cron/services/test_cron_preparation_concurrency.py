"""Cron preparation concurrency, batch prefetch, barrier-free pipeline, and offline contract tests."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from agentclaw.community.core.cron.protocols import DeviceBindingStatus
from agentclaw.community.core.cron.services import (
    cron_list_pipeline,
    cron_relay,
    cron_runtime_targets,
)
from agentclaw.community.core.cron.services.cron_relay import CronRelayService
from agentclaw.community.core.cron.services.cron_runtime_targets import (
    CronRuntimeTarget,
)
from agentclaw.community.core.devices.services.device_context import DeviceContext
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.runtime_binding.errors import CallerInstanceNotReadyError
from agentclaw.community.core.runtime_binding.models import (
    ResolvedRuntimeBinding,
    RuntimeBindingSource,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.baas_service import (
    BaasService,
)
from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from agentclaw.community.plugins.community.device_adapter_transport import (
    CommunityDeviceAdapterTransport,
)
from agentclaw.community.plugins.local.http_client import LocalHttpClient
from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
    NoopStoragePolicy,
)


def _target(binding_id: int = 1, **changes) -> CronRuntimeTarget:
    return replace(
        CronRuntimeTarget(
            bot_id=f"bot-{binding_id}",
            bot_name="Test Bot",
            owner_id="owner",
            bot_type="service",
            runtime_stage="online",
            binding_id=binding_id,
        ),
        **changes,
    )


def _binding_record(
    binding_id: int,
    *,
    provider: str = "baas",
    status: str = DeviceBindingStatus.ACTIVE,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=binding_id,
        status=status,
        device_provider=provider,
        device_id=f"device-{binding_id}",
    )


def _service() -> CronRelayService:
    provider = MagicMock()
    provider.get_device.return_value = SimpleNamespace(
        status=DeviceBindingStatus.ACTIVE,
        device_provider="baas",
    )
    provider.list_devices_by_runtime_binding.side_effect = (
        lambda *, binding_id, timeout: [f"device-{binding_id}"]
    )
    resolver = MagicMock()
    resolver.resolve_for_binding.side_effect = (
        lambda binding_id, user_id, **kwargs: DeviceContext(
            provider="baas",
            binding_id=binding_id,
            bot_id=kwargs["bot_id"],
            user_id=user_id,
            conn_info={"binding_id": binding_id},
        )
    )
    resolver.resolve_for_binding_invoke.side_effect = (
        lambda binding_id, user_id, **kwargs: DeviceContext(
            provider="baas",
            binding_id=binding_id,
            bot_id=kwargs["bot_id"],
            user_id=user_id,
            conn_info={"binding_id": binding_id, "device_affinity": user_id},
        )
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(return_value={"success": True, "data": []})
    return CronRelayService(
        bot_provider=MagicMock(),
        device_provider=provider,
        resolver=resolver,
        transport=transport,
        template_repo=MagicMock(),
        publish_repo=MagicMock(),
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )


# ── PR #4749: Event-loop non-blocking, bounded preparation & diagnostics (TC-09, TC-12) ──


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expand", "targeted"])
async def test_blocked_preparation_allows_event_loop_progress(operation):
    service = _service()
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    was_released: list[bool] = []
    worker_threads: list[str] = []

    def block():
        worker_threads.append(threading.current_thread().name)
        loop.call_soon_threadsafe(entered.set)
        was_released.append(release.wait(1))

    if operation == "expand":
        def get_device(**kwargs):
            block()
            return SimpleNamespace(
                status=DeviceBindingStatus.ACTIVE, device_provider="baas",
            )

        service._device_provider.get_device.side_effect = get_device
        work = service._expand_runtime_targets([_target()])
    else:
        def resolve(binding_id, user_id, **kwargs):
            block()
            return DeviceContext(
                provider="baas",
                binding_id=binding_id,
                bot_id=kwargs["bot_id"],
                user_id=user_id,
                conn_info={"binding_id": binding_id},
            )

        service._resolver.resolve_for_binding.side_effect = resolve
        work = service._forward_runtime_target_request(
            _target(caller_binding=True, authenticated_user_id="actor"),
            method="GET",
            path="/api/cron",
            body=None,
            params=None,
        )

    task = asyncio.create_task(work)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        release.set()
        result = await asyncio.wait_for(task, 2)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert was_released == [True]
    assert worker_threads[0].startswith("cron-io")
    if operation == "expand":
        assert result == ([replace(_target(), device_uuid="device-1")], [])
    else:
        assert result["success"] is True
        service._resolver.resolve_for_binding.assert_called_once_with(
            1, "actor", bot_id="bot-1",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expand", "targeted"])
async def test_preparation_is_concurrent_and_bounded(operation, monkeypatch):
    service = _service()
    bound = 2
    monkeypatch.setattr(cron_runtime_targets, "RUNTIME_DEVICE_QUERY_CONCURRENCY", bound)
    service._runtime_query_prepare_semaphore = asyncio.Semaphore(bound)
    loop = asyncio.get_running_loop()
    entered_bound = asyncio.Event()
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    peak = 0
    entered_ids: list[int] = []

    def block(binding_id):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            entered_ids.append(binding_id)
            if active == bound:
                loop.call_soon_threadsafe(entered_bound.set)
        try:
            assert release.wait(2), "event loop did not release preparation"
        finally:
            with lock:
                active -= 1

    targets = [_target(binding_id) for binding_id in range(5)]
    if operation == "expand":
        def get_device(*, binding_id):
            block(binding_id)
            return SimpleNamespace(
                status=DeviceBindingStatus.ACTIVE, device_provider="baas",
            )

        service._device_provider.get_device.side_effect = get_device
        work = service._expand_runtime_targets(targets)
    else:
        def resolve(binding_id, user_id, **kwargs):
            block(binding_id)
            return DeviceContext(
                provider="baas",
                binding_id=binding_id,
                bot_id=kwargs["bot_id"],
                user_id=user_id,
                conn_info={"binding_id": binding_id},
            )

        service._resolver.resolve_for_binding.side_effect = resolve
        work = asyncio.gather(*(
            service._forward_runtime_target_request(
                target, method="GET", path="/api/cron", body=None, params=None,
            )
            for target in targets
        ))

    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait_for(entered_bound.wait(), 3)
        with lock:
            assert len(entered_ids) == bound
        release.set()
        result = await asyncio.wait_for(task, 3)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert peak == bound
    assert set(entered_ids) == set(range(5))
    if operation == "expand":
        expanded, failed = result
        assert failed == []
        assert [target.binding_id for target in expanded] == list(range(5))
    else:
        assert all(item["success"] for item in result)


@pytest.mark.asyncio
async def test_targeted_transport_does_not_hold_preparation_permit():
    service = _service()
    service._runtime_query_prepare_semaphore = asyncio.Semaphore(1)
    transports_entered = 0
    both_entered = asyncio.Event()
    release = asyncio.Event()

    async def invoke(*args, **kwargs):
        nonlocal transports_entered
        transports_entered += 1
        if transports_entered == 2:
            both_entered.set()
        await release.wait()
        return {"success": True, "data": []}

    service._transport.invoke.side_effect = invoke
    work = asyncio.gather(*(
        service._forward_runtime_target_request(
            _target(binding_id), method="GET", path="/api/cron", body=None, params=None,
        )
        for binding_id in (1, 2)
    ))
    try:
        await asyncio.wait_for(both_entered.wait(), 2)
    finally:
        release.set()
        await work
    assert transports_entered == 2


@pytest.mark.asyncio
async def test_supplied_device_skips_provider_read():
    service = _service()
    target = _target()
    result = await service._expand_runtime_target(
        target,
        device=SimpleNamespace(
            status=DeviceBindingStatus.ACTIVE, device_provider="local",
        ),
    )
    assert result == ([target], [])
    service._device_provider.get_device.assert_not_called()


@pytest.mark.asyncio
async def test_expansion_read_failure_preserves_classification():
    service = _service()
    service._device_provider.get_device.side_effect = LookupError("device missing")
    expanded, failed = await service._expand_runtime_targets([_target()])
    assert expanded == []
    assert failed[0]["reason"] == "device_unavailable"
    assert failed[0]["message"] == "device missing"
    service._device_provider.list_devices_by_runtime_binding.assert_not_called()


@pytest.mark.asyncio
async def test_targeted_resolution_failure_propagates_and_releases_permit():
    service = _service()
    service._runtime_query_prepare_semaphore = asyncio.Semaphore(1)
    failure = LookupError("binding missing")
    service._resolver.resolve_for_binding.side_effect = failure
    with pytest.raises(LookupError) as raised:
        await service._forward_runtime_target_request(
            _target(), method="GET", path="/api/cron", body=None, params=None,
        )
    assert raised.value is failure
    service._transport.invoke.assert_not_called()
    assert not service._runtime_query_prepare_semaphore.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE"])
async def test_targeted_forwarding_preserves_payload_identity_and_timeout(method):
    service = _service()
    target = _target(
        caller_binding=True, authenticated_user_id="actor", device_uuid="selected-device",
    )
    body = {"name": "test job"}
    params = {"limit": 3}
    result = await service._forward_runtime_target_request(
        target, method=method, path="/api/cron", body=body, params=params,
    )
    assert result["success"] is True
    service._resolver.resolve_for_binding.assert_called_once_with(
        1, "actor", bot_id="bot-1", device_uuid="selected-device",
    )
    timeout = (
        cron_runtime_targets.CRON_READ_TIMEOUT_SECONDS
        if method == "GET"
        else cron_runtime_targets.CRON_WRITE_TIMEOUT_SECONDS
    )
    service._transport.invoke.assert_awaited_once_with(
        {"binding_id": 1}, method, "/api/cron", body, params, timeout=timeout,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expand", "prepare", "targeted"])
@pytest.mark.parametrize("fails", [False, True])
async def test_preparation_diagnostics_exclude_connection_credentials(
    operation, fails, monkeypatch, caplog,
):
    service = _service()
    monkeypatch.setattr(
        cron_runtime_targets, "logger", logging.getLogger("cron-preparation-test")
    )
    secret = "dummy"
    if operation == "expand":
        if fails:
            service._device_provider.get_device.side_effect = LookupError(secret)
        work = service._expand_runtime_targets([_target()])
    elif operation == "prepare":
        if fails:
            service._resolver.resolve_for_binding_invoke.side_effect = LookupError(secret)
        else:
            service._resolver.resolve_for_binding_invoke.side_effect = None
            service._resolver.resolve_for_binding_invoke.return_value = DeviceContext(
                provider="baas",
                binding_id=1,
                bot_id="bot-1",
                user_id="owner",
                conn_info={"token": secret, "headers": {"Authorization": secret}},
            )
        work = service._prepare_runtime_query_async(
            _target(device_uuid="dev-1"),
            device=_binding_record(1, provider="baas"),
            bot={"bot_type": "service"},
        )
    else:
        if fails:
            service._resolver.resolve_for_binding.side_effect = LookupError(secret)
        else:
            service._resolver.resolve_for_binding.side_effect = None
            service._resolver.resolve_for_binding.return_value = DeviceContext(
                provider="baas",
                binding_id=1,
                bot_id="bot-1",
                user_id="owner",
                conn_info={"token": secret, "headers": {"Authorization": secret}},
            )
        work = service._forward_runtime_target_request(
            _target(), method="GET", path="/api/cron", body=None, params=None,
        )
    with caplog.at_level(logging.INFO):
        if operation == "targeted" and fails:
            with pytest.raises(LookupError):
                await work
        else:
            await work
    assert "cron.prepare.request" in caplog.text
    assert f"operation={operation}" in caplog.text
    assert "bot_id=bot-1" in caplog.text
    assert "binding_id=1" in caplog.text
    assert "runtime_stage=online" in caplog.text
    assert ("cron.prepare.failed" if fails else "cron.prepare.succeeded") in caplog.text
    assert "elapsed_ms=" in caplog.text
    if operation in ("prepare", "targeted") and not fails:
        assert "queue_ms=" in caplog.text
    if fails and operation != "prepare":
        assert "exception_type=LookupError" in caplog.text
    assert secret not in caplog.text


# ── TC-03: Batch publish + batch device prefetch -> zero duplicate DB reads ──


@pytest.mark.asyncio
async def test_list_all_crons_batches_publish_and_device_reads_with_zero_point_lookups(caplog):
    bots = [
        # Service bot 1: no VALIDATING, has ACTIVE retained-verify (binding 102) + online (103)
        {"id": 1, "bot_id": "svc-retained-active", "bot_name": "S1", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 101},
        # Service bot 2: no VALIDATING, retained-verify (202) is RELEASED -> silently skipped
        {"id": 2, "bot_id": "svc-retained-inactive", "bot_name": "S2", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 201},
        # Service bot 3: no VALIDATING, retained-verify (302) missing -> silently skipped
        {"id": 3, "bot_id": "svc-retained-missing", "bot_name": "S3", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 301},
        # Service bot 4: has VALIDATING (402) + SUCCESS (403)
        {"id": 4, "bot_id": "svc-validating", "bot_name": "S4", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 401},
        # Personal BaaS bot
        {"id": 5, "bot_id": "personal-baas", "bot_name": "P1", "owner_id": "owner-1",
         "bot_type": "personal", "binding_id": 501},
    ]
    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}

    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.return_value = {
        (1, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=11, status=PublishStatus.SUCCESS.value, ext={"binding": {"verify": 102, "online": 103}},
        ),
        (2, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=21, status=PublishStatus.SUCCESS.value, ext={"binding": {"verify": 202, "online": 203}},
        ),
        (3, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=31, status=PublishStatus.SUCCESS.value, ext={"binding": {"verify": 302, "online": 303}},
        ),
        (4, PublishStatus.VALIDATING.value): SimpleNamespace(
            id=41, status=PublishStatus.VALIDATING.value, ext={"binding": {"verify": 402}},
        ),
        (4, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=42, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 403}},
        ),
    }

    device_provider = MagicMock()
    devices_map = {
        101: _binding_record(101, provider="baas"),
        102: _binding_record(102, provider="baas"),
        103: _binding_record(103, provider="baas"),
        201: _binding_record(201, provider="baas"),
        202: _binding_record(202, provider="baas", status=DeviceBindingStatus.RELEASED),
        203: _binding_record(203, provider="baas"),
        301: _binding_record(301, provider="baas"),
        # 302 intentionally absent from DB
        303: _binding_record(303, provider="baas"),
        401: _binding_record(401, provider="baas"),
        402: _binding_record(402, provider="baas"),
        403: _binding_record(403, provider="baas"),
        501: _binding_record(501, provider="baas"),
    }
    device_provider.get_devices_by_ids.return_value = devices_map
    device_provider.list_devices_by_runtime_binding.side_effect = (
        lambda *, binding_id, timeout: [f"dev-{binding_id}"]
    )

    resolver = MagicMock()
    resolver.resolve_for_binding_invoke.side_effect = (
        lambda binding_id, operator_id, *, bot_id, device_uuid=None, binding=None, bot=None: DeviceContext(
            provider="baas",
            binding_id=binding_id,
            bot_id=bot_id,
            user_id=operator_id,
            conn_info={"binding_id": binding_id, "device_uuid": device_uuid},
        )
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(
        side_effect=lambda conn, *a, **kw: {
            "success": True,
            "data": [{"id": f"job-{conn['binding_id']}"}],
        }
    )

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=resolver,
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    with caplog.at_level(logging.INFO):
        result = await svc.list_all_crons(user_id="owner-1", nick_name="Owner", bot_id="all")

    assert result["failed_targets"] == []
    returned_jobs = {item["id"] for item in result["data"]}
    assert returned_jobs == {
        "job-101", "job-102", "job-103",
        "job-201", "job-203",
        "job-301", "job-303",
        "job-401", "job-402", "job-403",
        "job-501",
    }
    publish_repo.get_latest_by_source_bots_and_statuses.assert_called_once()
    assert publish_repo.get_latest_by_source_bots_and_statuses.call_args.kwargs["resolve_artifacts"] is False
    publish_repo.get_latest_by_source_bot_and_status.assert_not_called()
    device_provider.get_devices_by_ids.assert_called_once()
    device_provider.get_device.assert_not_called()
    resolver.resolve_for_bot.assert_not_called()
    resolver.resolve_for_binding.assert_not_called()
    assert "cron.list.summary" in caplog.text
    assert "phase1_ms=" in caplog.text
    assert "pipeline_ms=" in caplog.text
    assert "total_ms=" in caplog.text
    assert "bot_count=5" in caplog.text


# ── TC-04: Full safety routing matrix with real DeviceContextResolver ──


@pytest.mark.asyncio
async def test_resolve_for_binding_invoke_safety_routing_matrix_with_real_resolver():
    bots = [
        {"id": 1, "bot_id": "svc-baas", "bot_name": "SvcBaas", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 10, "active_engine": "openclaw"},
        {"id": 2, "bot_id": "personal-baas", "bot_name": "PersBaas", "owner_id": "owner-1",
         "bot_type": "personal", "binding_id": 20, "active_engine": "claude_code"},
        {"id": 3, "bot_id": "caller-baas", "bot_name": "CallerBaas", "owner_id": "owner-1",
         "bot_type": "service", "call_type": "caller", "binding_id": 30, "active_engine": "claude_code"},
        {"id": 4, "bot_id": "desktop-baas", "bot_name": "DeskBaas", "owner_id": "owner-1",
         "bot_type": "desktop", "binding_id": 40, "active_engine": "openclaw"},
        {"id": 5, "bot_id": "arca-personal", "bot_name": "ArcaPers", "owner_id": "owner-1",
         "bot_type": "personal", "binding_id": 50, "active_engine": "openclaw"},
        {"id": 6, "bot_id": "local-personal", "bot_name": "LocalPers", "owner_id": "owner-1",
         "bot_type": "personal", "binding_id": 60, "active_engine": "openclaw"},
        {"id": 7, "bot_id": "teclaw-caller", "bot_name": "TeclawCaller", "owner_id": "owner-1",
         "bot_type": "service", "call_type": "caller", "binding_id": 70, "active_engine": "teclaw"},
    ]
    devices_map = {
        10: _binding_record(10, provider="baas"),
        11: _binding_record(11, provider="baas"),
        20: _binding_record(20, provider="baas"),
        31: _binding_record(31, provider="baas"),
        40: _binding_record(40, provider="baas"),
        50: _binding_record(50, provider="arca"),
        60: _binding_record(60, provider="local"),
        70: _binding_record(70, provider="teclaw"),
        71: _binding_record(71, provider="teclaw"),
    }

    binding_repo = MagicMock()
    binding_repo.get_active_by_bot_and_owner.side_effect = lambda bid, uid: {
        "desktop-baas": devices_map[40],
        "arca-personal": devices_map[50],
        "local-personal": devices_map[60],
    }[bid]
    binding_repo.get_by_id.side_effect = lambda bid: devices_map.get(bid)

    bot_repo = MagicMock()
    bot_repo.get_by_id_and_owner.side_effect = lambda bid, uid: next(
        (b for b in bots if b["bot_id"] == bid and b["owner_id"] == uid), None
    )
    bot_repo.get_by_id_and_entity.return_value = None

    baas_builder = MagicMock()
    baas_builder.build.side_effect = lambda b, uid, device_uuid=None: {
        "type": "desktop", "bind_id": b.id, "built_by": "baas_builder",
    }
    arca_builder = MagicMock()
    arca_builder.build.side_effect = lambda b, uid, device_uuid=None: {
        "type": "arca", "binding_id": b.id, "built_by": "arca_builder",
    }
    local_builder = MagicMock()
    local_builder.build.side_effect = lambda b, uid, device_uuid=None: {
        "type": "local", "binding_id": b.id, "built_by": "local_builder",
    }
    teclaw_builder = MagicMock()
    teclaw_builder.build.side_effect = AssertionError("teclaw_builder must not be called")

    real_resolver = DeviceContextResolver(
        binding_repository=binding_repo,
        bot_repository=bot_repo,
        arca_builder=arca_builder,
        baas_builder=baas_builder,
        teclaw_builder=teclaw_builder,
        local_builder=local_builder,
    )

    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}
    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.return_value = {
        (1, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=100, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 11}},
        ),
        (7, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=700, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 71}},
        ),
    }
    device_provider = MagicMock()
    device_provider.get_devices_by_ids.return_value = devices_map
    device_provider.list_devices_by_runtime_binding.side_effect = (
        lambda *, binding_id, timeout: [f"dev-{binding_id}"]
    )
    runtime_bindings = MagicMock()
    runtime_bindings.resolve.return_value = ResolvedRuntimeBinding(
        31, RuntimeBindingSource.CALLER_INSTANCE
    )

    observed_conns: dict[int, dict] = {}

    async def invoke(conn_info, method, path, body=None, params=None, *, timeout=None):
        observed_conns[conn_info["binding_id"]] = dict(conn_info)
        return {"success": True, "data": [{"id": f"task-{conn_info['binding_id']}"}]}

    transport = MagicMock()
    transport.invoke = AsyncMock(side_effect=invoke)

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=real_resolver,
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=runtime_bindings,
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    result = await svc.list_all_crons(
        user_id="owner-1",
        nick_name="Owner",
        bot_id="all",
        authenticated_user_id="caller-actor",
    )

    assert result["failed_targets"] == []
    # Lightweight invoke path (no builder call, zero binding_repo.get_by_id reads).
    assert binding_repo.get_by_id.call_count == 0
    # Desktop (40) is the ONLY target that called baas_builder.
    assert [call.args[0].id for call in baas_builder.build.call_args_list] == [40]
    assert [call.args[0].id for call in arca_builder.build.call_args_list] == [50]
    assert [call.args[0].id for call in local_builder.build.call_args_list] == [60]

    # Caller BaaS (31) preserves authenticated_user_id AND non-owner bot metadata.
    assert observed_conns[31]["device_affinity"] == "caller-actor"
    assert observed_conns[31]["bot_type"] == "service"
    assert observed_conns[31]["engine_type"] == "claude_code"
    assert observed_conns[31]["device_uuid"] == "dev-31"
    # Personal BaaS (20) & Service draft/online BaaS (10, 11) use invoke path.
    assert observed_conns[20]["engine_type"] == "claude_code"
    assert observed_conns[20]["bot_type"] == "personal"
    assert observed_conns[10]["device_uuid"] == "dev-10"
    assert observed_conns[11]["device_uuid"] == "dev-11"
    # Teclaw Caller (70, 71) stays on shared service stages, never calls runtime_bindings.resolve.
    assert runtime_bindings.resolve.call_count == 1
    assert runtime_bindings.resolve.call_args.args[0].bot_id == "caller-baas"
    assert observed_conns[70]["engine_type"] == "teclaw"
    assert observed_conns[71]["engine_type"] == "teclaw"
    assert observed_conns[70]["device_affinity"] == "owner-1"


# ── TC-06: End-to-end BaaS /http-info offline contract equivalence ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "payload", "expected_reason", "expect_error_log"),
    [
        (404, {"detail": {"error": "BOT_NOT_FOUND"}}, "device_unavailable", False),
        (503, {"detail": {"error": "NO_ACTIVE_DEVICES"}}, "device_unavailable", False),
        (502, {"detail": "bad gateway"}, "cron_api_failed", True),
    ],
)
@pytest.mark.parametrize("is_caller", [False, True])
async def test_baas_http_info_offline_vs_transient_classification_end_to_end(
    status_code, payload, expected_reason, expect_error_log, is_caller, monkeypatch,
):
    baas_http = LocalHttpClient()
    req = httpx.Request("GET", "http://baas.test/api/v1/bots/dev-10/http-info")
    err_resp = httpx.Response(status_code, json=payload, request=req)
    baas_http.set_response("get", err_resp)

    binding_repo = MagicMock()
    binding_repo.get_by_id.return_value = _binding_record(10, provider="baas")

    baas_service = BaasService(
        deploy_composer=ManagedDeployConfigComposer(
            storage_path=MagicMock(),
            sandbox_registry=MagicMock(),
            bot_repo=MagicMock(),
            storage_policy=NoopStoragePolicy(),
        ),
        startup_script_reader=MagicMock(**{"get_body.return_value": ""}),
        baas_api_base="http://baas.test",
        tenant="test-tenant",
        template_uuid="tpl",
        bot_repo=MagicMock(),
        bot_publish_repo=MagicMock(),
        system_config_service=MagicMock(),
        storage_path=MagicMock(),
        device_binding_repo=binding_repo,
        default_ttl_minutes=10080,
        sandbox_registry=MagicMock(),
        http_client=baas_http,
        general_http_client=LocalHttpClient(base_url=""),
        secret_resolver=MagicMock(),
        common_whitelist_service=MagicMock(),
        outbound_rule_provider=MagicMock(),
    )
    transport = CommunityDeviceAdapterTransport(baas_service)

    bot = {
        "id": 1,
        "bot_id": "bot-baas",
        "bot_name": "BaasBot",
        "owner_id": "owner-1",
        "bot_type": "service" if is_caller else "personal",
        "call_type": "caller" if is_caller else "owner",
        "binding_id": 10,
    }
    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": [bot]}
    device_provider = MagicMock()
    device_provider.get_devices_by_ids.return_value = {10: _binding_record(10, provider="baas")}
    device_provider.list_devices_by_runtime_binding.return_value = ["dev-10"]
    runtime_bindings = MagicMock()
    runtime_bindings.resolve.return_value = ResolvedRuntimeBinding(
        10, RuntimeBindingSource.CALLER_INSTANCE
    )
    resolver = MagicMock()
    resolver.resolve_for_binding_invoke.return_value = DeviceContext(
        provider="baas",
        binding_id=10,
        bot_id="bot-baas",
        user_id="viewer" if is_caller else "owner-1",
        conn_info={"binding_id": 10, "engine_port": 20003},
    )

    relay_log = MagicMock()
    targets_log = MagicMock()
    monkeypatch.setattr(cron_relay, "logger", relay_log)
    monkeypatch.setattr(cron_runtime_targets, "logger", targets_log)

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=resolver,
        template_repo=MagicMock(),
        publish_repo=MagicMock(get_latest_by_source_bots_and_statuses=MagicMock(return_value={})),
        runtime_bindings=runtime_bindings,
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    result = await svc.list_all_crons(
        user_id="owner-1", nick_name="Owner", bot_id="all", authenticated_user_id="viewer"
    )
    assert result["data"] == []
    assert len(result["failed_targets"]) == 1
    assert result["failed_targets"][0]["reason"] == expected_reason
    if expect_error_log:
        assert (relay_log.error.call_count + targets_log.error.call_count) >= 1
    else:
        relay_log.error.assert_not_called()
        targets_log.error.assert_not_called()


# ── TC-07: Bounded concurrent Caller resolution + Teclaw shared-instance boundary ──


@pytest.mark.asyncio
async def test_concurrent_caller_resolution_is_bounded_and_excludes_teclaw(monkeypatch):
    bound = 2
    monkeypatch.setattr(cron_list_pipeline, "RUNTIME_CALLER_RESOLVE_CONCURRENCY", bound)
    loop = asyncio.get_running_loop()
    entered_bound = asyncio.Event()
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    peak = 0
    resolve_threads: list[str] = []
    resolved_actors: list[tuple[str, str]] = []

    caller_bots = [
        {
            "id": i,
            "bot_id": f"caller-{i}",
            "bot_name": f"Caller {i}",
            "owner_id": "owner-1",
            "bot_type": "service",
            "call_type": "caller",
            "active_engine": "openclaw",
            "binding_id": 100 + i,
        }
        for i in range(1, 6)
    ]
    teclaw_caller = {
        "id": 99,
        "bot_id": "teclaw-caller",
        "bot_name": "Teclaw Caller",
        "owner_id": "owner-1",
        "bot_type": "service",
        "call_type": "caller",
        "active_engine": "teclaw",
        "binding_id": 900,
    }
    bots = caller_bots + [teclaw_caller]

    def resolve_binding(req):
        nonlocal active, peak
        resolve_threads.append(threading.current_thread().name)
        resolved_actors.append((req.bot_id, req.actor_user_id))
        with lock:
            active += 1
            peak = max(peak, active)
            if active == bound:
                loop.call_soon_threadsafe(entered_bound.set)
        try:
            assert release.wait(2)
        finally:
            with lock:
                active -= 1
        if req.bot_id == "caller-3":
            raise CallerInstanceNotReadyError("caller-3 not provisioned")
        idx = int(req.bot_id.split("-")[1])
        return ResolvedRuntimeBinding(200 + idx, RuntimeBindingSource.CALLER_INSTANCE)

    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}
    runtime_bindings = MagicMock()
    runtime_bindings.resolve.side_effect = resolve_binding
    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.return_value = {
        (99, PublishStatus.SUCCESS.value): SimpleNamespace(
            id=991, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 901}},
        )
    }
    devices = {
        **{200 + i: _binding_record(200 + i, provider="baas") for i in (1, 2, 4, 5)},
        900: _binding_record(900, provider="teclaw"),
        901: _binding_record(901, provider="teclaw"),
    }
    device_provider = MagicMock()
    device_provider.get_devices_by_ids.return_value = devices
    device_provider.list_devices_by_runtime_binding.side_effect = (
        lambda *, binding_id, timeout: [f"dev-{binding_id}"]
    )
    resolver = MagicMock()
    resolver.resolve_for_binding_invoke.side_effect = (
        lambda binding_id, operator_id, *, bot_id, device_uuid=None, binding=None, bot=None: DeviceContext(
            provider="teclaw" if binding_id >= 900 else "baas",
            binding_id=binding_id,
            bot_id=bot_id,
            user_id=operator_id,
            conn_info={"binding_id": binding_id, "operator_id": operator_id},
        )
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(
        side_effect=lambda conn, *a, **kw: {
            "success": True, "data": [{"id": f"job-{conn['binding_id']}"}],
        }
    )

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=resolver,
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=runtime_bindings,
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    task = asyncio.create_task(
        svc.list_all_crons(
            user_id="owner-1",
            nick_name="Owner",
            bot_id="all",
            authenticated_user_id="viewer-actor",
        )
    )
    try:
        await asyncio.wait_for(entered_bound.wait(), 2)
        release.set()
        result = await asyncio.wait_for(task, 3)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert peak == bound
    assert all(name.startswith("cron-io") for name in resolve_threads)
    assert all(actor == "viewer-actor" for _, actor in resolved_actors)
    assert "teclaw-caller" not in {bid for bid, _ in resolved_actors}
    assert [f["bot_id"] for f in result["failed_targets"]] == ["caller-3"]
    assert result["failed_targets"][0]["reason"] == "caller_unavailable"
    assert {item["id"] for item in result["data"]} == {
        "job-201", "job-202", "job-204", "job-205", "job-900", "job-901",
    }


# ── TC-08: Barrier-free expand -> fetch pipeline ──


@pytest.mark.asyncio
async def test_pipeline_fetches_ready_targets_without_waiting_for_slow_expansion():
    slow_expand_entered = asyncio.Event()
    release_slow_expand = threading.Event()
    fast_fetches_done = asyncio.Event()
    completed_before_release: list[int] = []
    loop = asyncio.get_running_loop()

    bots = [
        {"id": 1, "bot_id": "slow-svc", "bot_name": "SlowSvc", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 10},
        {"id": 2, "bot_id": "fast-personal", "bot_name": "FastPers", "owner_id": "owner-1",
         "bot_type": "personal", "binding_id": 20},
        {"id": 3, "bot_id": "fast-arca-svc", "bot_name": "FastArca", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 30},
        {"id": 4, "bot_id": "fast-baas-svc", "bot_name": "FastBaas", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 40},
    ]
    devices = {
        10: _binding_record(10, provider="baas"),
        20: _binding_record(20, provider="baas"),
        30: _binding_record(30, provider="arca"),
        40: _binding_record(40, provider="baas"),
    }

    def list_devices(*, binding_id, timeout):
        if binding_id == 10:
            loop.call_soon_threadsafe(slow_expand_entered.set)
            assert release_slow_expand.wait(3)
            return ["dev-10-a", "dev-10-b"]
        return [f"dev-{binding_id}"]

    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}
    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.return_value = {}
    device_provider = MagicMock()
    device_provider.get_devices_by_ids.return_value = devices
    device_provider.list_devices_by_runtime_binding.side_effect = list_devices

    resolver = MagicMock()
    resolver.resolve_for_bot.side_effect = lambda bid, uid, **kw: DeviceContext(
        provider="arca", binding_id=30, bot_id=bid, user_id=uid, conn_info={"binding_id": 30}
    )
    resolver.resolve_for_binding_invoke.side_effect = (
        lambda binding_id, uid, *, bot_id, device_uuid=None, binding=None, bot=None: DeviceContext(
            provider="baas",
            binding_id=binding_id,
            bot_id=bot_id,
            user_id=uid,
            conn_info={"binding_id": binding_id, "device_uuid": device_uuid},
        )
    )

    async def invoke(conn_info, *args, **kwargs):
        bid = conn_info["binding_id"]
        if not release_slow_expand.is_set():
            completed_before_release.append(bid)
            if {20, 30, 40}.issubset(set(completed_before_release)):
                fast_fetches_done.set()
        return {"success": True, "data": [{"id": f"job-{bid}-{conn_info.get('device_uuid', 's')}"}]}

    transport = MagicMock()
    transport.invoke = AsyncMock(side_effect=invoke)

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=resolver,
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    task = asyncio.create_task(
        svc.list_all_crons(user_id="owner-1", nick_name="Owner", bot_id="all")
    )
    try:
        await asyncio.wait_for(slow_expand_entered.wait(), 2)
        # All 3 ready targets MUST finish transport.invoke while slow-svc is still expanding!
        await asyncio.wait_for(fast_fetches_done.wait(), 2)
        assert {20, 30, 40}.issubset(set(completed_before_release))
        release_slow_expand.set()
        result = await asyncio.wait_for(task, 3)
    finally:
        release_slow_expand.set()
        await asyncio.gather(task, return_exceptions=True)

    assert result["failed_targets"] == []
    # Deterministic ordering follows input bot order (slow-svc first despite finishing last).
    assert [row["bot_id"] for row in result["data"]] == [
        "slow-svc", "slow-svc", "fast-personal", "fast-arca-svc", "fast-baas-svc",
    ]


# ── TC-13: Batch fallback & error isolation ──


@pytest.mark.asyncio
async def test_batch_prefetch_failures_gracefully_fall_back_with_per_bot_isolation():
    bots = [
        {"id": 1, "bot_id": "svc-ok", "bot_name": "OkSvc", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 10},
        {"id": 2, "bot_id": "svc-pub-err", "bot_name": "ErrSvc", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 20},
    ]
    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}

    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.side_effect = RuntimeError("batch sql err")

    def single_publish(*, source_bot_pk, status, env):
        if source_bot_pk == 2:
            raise RuntimeError("bot-2 publish db err")
        if status == PublishStatus.SUCCESS.value:
            return SimpleNamespace(
                id=11, status=PublishStatus.SUCCESS.value, ext={"binding": {"verify": 11, "online": 12}},
            )
        return None

    publish_repo.get_latest_by_source_bot_and_status.side_effect = single_publish

    device_provider = MagicMock()
    device_provider.get_devices_by_ids.side_effect = RuntimeError("device batch err")
    device_provider.get_device.side_effect = lambda *, binding_id: _binding_record(
        binding_id, provider="baas"
    )
    device_provider.list_devices_by_runtime_binding.side_effect = (
        lambda *, binding_id, timeout: [f"dev-{binding_id}-a", f"dev-{binding_id}-b"]
    )

    resolver = MagicMock()
    resolver.resolve_for_binding_invoke.side_effect = (
        lambda binding_id, uid, *, bot_id, device_uuid=None, binding=None, bot=None: DeviceContext(
            provider="baas",
            binding_id=binding_id,
            bot_id=bot_id,
            user_id=uid,
            conn_info={"binding_id": binding_id, "device_uuid": device_uuid},
        )
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(
        side_effect=lambda conn, *a, **kw: {
            "success": True,
            "data": [{"id": f"job-{conn['binding_id']}-{conn['device_uuid']}"}],
        }
    )

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=resolver,
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    result = await svc.list_all_crons(user_id="owner-1", nick_name="Owner", bot_id="all")

    # svc-pub-err records publish_query_failed for verify/online while its draft and svc-ok succeed.
    assert any(
        f["bot_id"] == "svc-pub-err" and f["reason"] == "publish_query_failed"
        for f in result["failed_targets"]
    )
    assert any(row["bot_id"] == "svc-ok" and row["runtime_stage"] == "verify" for row in result["data"])
    assert any(row["bot_id"] == "svc-ok" and row["runtime_stage"] == "online" for row in result["data"])
    # Fallback STILL deduplicates per-binding get_device (each binding queried at most once!).
    queried_bindings = [call.kwargs["binding_id"] for call in device_provider.get_device.call_args_list]
    assert len(queried_bindings) == len(set(queried_bindings))
    # Fallback STILL avoids duplicate SUCCESS lookup for svc-ok (1 VALIDATING + 1 SUCCESS = 2).
    ok_pub_calls = [
        call.kwargs["status"]
        for call in publish_repo.get_latest_by_source_bot_and_status.call_args_list
        if call.kwargs["source_bot_pk"] == 1
    ]
    assert ok_pub_calls == [PublishStatus.VALIDATING.value, PublishStatus.SUCCESS.value]


@pytest.mark.asyncio
async def test_batch_complete_missing_and_inactive_devices_do_not_requery_provider():
    bots = [
        {"id": 1, "bot_id": "missing-personal", "bot_name": "MP", "owner_id": "owner-1",
         "bot_type": "personal", "binding_id": 10},
        {"id": 2, "bot_id": "inactive-svc", "bot_name": "IS", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 20},
    ]
    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}
    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.return_value = {}
    device_provider = MagicMock()
    # binding 10 missing, binding 20 PENDING
    device_provider.get_devices_by_ids.return_value = {
        20: _binding_record(20, provider="baas", status=DeviceBindingStatus.PENDING),
    }

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=MagicMock(invoke=AsyncMock()),
        resolver=MagicMock(),
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    result = await svc.list_all_crons(user_id="owner-1", nick_name="Owner", bot_id="all")
    assert result["data"] == []
    reasons = {f["bot_id"]: f["reason"] for f in result["failed_targets"]}
    assert reasons == {
        "missing-personal": "device_unavailable",
        "inactive-svc": "binding_not_active",
    }
    device_provider.get_device.assert_not_called()
    device_provider.list_devices_by_runtime_binding.assert_not_called()


@pytest.mark.asyncio
async def test_fallback_retained_verify_device_error_skips_silently_and_desktop_bot_guard():
    bots = [
        {"id": 1, "bot_id": "svc-retained-err", "bot_name": "SE", "owner_id": "owner-1",
         "bot_type": "service", "binding_id": 10},
    ]
    bot_provider = MagicMock()
    bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}
    publish_repo = MagicMock()
    publish_repo.get_latest_by_source_bots_and_statuses.side_effect = RuntimeError("batch off")
    publish_repo.get_latest_by_source_bot_and_status.side_effect = (
        lambda *, source_bot_pk, status, env: (
            SimpleNamespace(
                id=11, status=PublishStatus.SUCCESS.value, ext={"binding": {"verify": 11, "online": 12}},
            )
            if status == PublishStatus.SUCCESS.value
            else None
        )
    )
    device_provider = MagicMock()
    device_provider.get_devices_by_ids.side_effect = RuntimeError("batch off")

    def get_device(*, binding_id):
        if binding_id == 11:
            raise LookupError("retained verify binding gone")
        return _binding_record(binding_id, provider="local")

    device_provider.get_device.side_effect = get_device
    resolver = MagicMock()
    resolver.resolve_for_bot.return_value = DeviceContext(
        provider="local", binding_id=10, bot_id="svc-retained-err", user_id="owner-1",
        conn_info={"binding_id": 10},
    )
    resolver.resolve_for_binding.return_value = DeviceContext(
        provider="local", binding_id=12, bot_id="svc-retained-err", user_id="owner-1",
        conn_info={"binding_id": 12},
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(
        side_effect=lambda *a, **kw: {"success": True, "data": [{"id": "job-1"}]}
    )

    svc = CronRelayService(
        bot_provider=bot_provider,
        device_provider=device_provider,
        transport=transport,
        resolver=resolver,
        template_repo=MagicMock(),
        publish_repo=publish_repo,
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
        bot_repository=MagicMock(),
    )

    result = await svc.list_all_crons(user_id="owner-1", nick_name="Owner", bot_id="all")
    # Retained-verify read error must be silently skipped (not in failed_targets).
    assert result["failed_targets"] == []
    assert {row["runtime_stage"] for row in result["data"]} == {"draft", "online"}

    # Defense-in-depth: bot={"bot_type": "desktop"} blocks invoke shortcut even if target.bot_type differs.
    assert svc._can_use_binding_invoke(
        _target(bot_type="personal"),
        _binding_record(10, provider="baas"),
        bot={"bot_type": "desktop"},
    ) is False
