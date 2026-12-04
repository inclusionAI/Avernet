"""Synchronous Cron preparation must not block unrelated event-loop work."""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.cron.protocols import DeviceBindingStatus
from agentclaw.community.core.cron.services import cron_runtime_targets
from agentclaw.community.core.cron.services.cron_relay import CronRelayService
from agentclaw.community.core.cron.services.cron_runtime_targets import CronRuntimeTarget
from agentclaw.community.core.devices.services.device_context import DeviceContext


def _target(binding_id=1, **changes):
    return replace(
        CronRuntimeTarget(
            bot_id=f"bot-{binding_id}", bot_name="Test Bot", owner_id="owner",
            bot_type="service", runtime_stage="online", binding_id=binding_id,
        ),
        **changes,
    )


def _service():
    provider = MagicMock()
    provider.get_device.return_value = SimpleNamespace(
        status=DeviceBindingStatus.ACTIVE, device_provider="baas",
    )
    provider.list_devices_by_runtime_binding.side_effect = (
        lambda *, binding_id, timeout: [f"device-{binding_id}"]
    )
    resolver = MagicMock()
    resolver.resolve_for_binding.side_effect = (
        lambda binding_id, user_id, **kwargs: DeviceContext(
            provider="baas", binding_id=binding_id, bot_id=kwargs["bot_id"],
            user_id=user_id, conn_info={"binding_id": binding_id},
        )
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(return_value={"success": True, "data": []})
    return CronRelayService(
        bot_provider=MagicMock(), device_provider=provider, resolver=resolver,
        transport=transport, template_repo=MagicMock(), publish_repo=MagicMock(),
        runtime_bindings=MagicMock(), collaborators=MagicMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expand", "targeted"])
async def test_blocked_preparation_allows_event_loop_progress(operation):
    service = _service()
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    was_released = []

    def block():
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
                provider="baas", binding_id=binding_id, bot_id=kwargs["bot_id"],
                user_id=user_id, conn_info={"binding_id": binding_id},
            )

        service._resolver.resolve_for_binding.side_effect = resolve
        work = service._forward_runtime_target_request(
            _target(caller_binding=True, authenticated_user_id="actor"),
            method="GET", path="/api/cron", body=None, params=None,
        )

    task = asyncio.create_task(work)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        # This coroutine releases the worker before its finite safety deadline.
        release.set()
        result = await asyncio.wait_for(task, 2)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert was_released == [True]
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
    entered_ids = []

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
                provider="baas", binding_id=binding_id, bot_id=kwargs["bot_id"],
                user_id=user_id, conn_info={"binding_id": binding_id},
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
        target, device=SimpleNamespace(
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
    kwargs = {"timeout": cron_runtime_targets.CRON_READ_TIMEOUT_SECONDS} if method == "GET" else {}
    service._transport.invoke.assert_awaited_once_with(
        {"binding_id": 1}, method, "/api/cron", body, params, **kwargs,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expand", "targeted"])
@pytest.mark.parametrize("fails", [False, True])
async def test_preparation_diagnostics_exclude_connection_credentials(
    operation, fails, monkeypatch, caplog,
):
    service = _service()
    monkeypatch.setattr(cron_runtime_targets, "logger", logging.getLogger("cron-preparation-test"))
    secret = "dummy"
    if operation == "expand":
        if fails:
            service._device_provider.get_device.side_effect = LookupError(secret)
        work = service._expand_runtime_targets([_target()])
    else:
        if fails:
            service._resolver.resolve_for_binding.side_effect = LookupError(secret)
        else:
            service._resolver.resolve_for_binding.side_effect = None
            service._resolver.resolve_for_binding.return_value = DeviceContext(
                provider="baas", binding_id=1, bot_id="bot-1", user_id="owner",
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
    if fails:
        assert "exception_type=LookupError" in caplog.text
    assert secret not in caplog.text
