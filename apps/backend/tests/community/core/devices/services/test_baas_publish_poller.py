"""Tests for BaasPublishPoller — 轮询 BaaS publish 状态、触发 PENDING→ACTIVE."""

import threading
import time
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.devices.services.baas_publish_poller import BaasPublishPoller


@pytest.fixture
def fake_baas():
    """Fake BaasService — 可配置 publish 状态序列。"""
    m = MagicMock()
    m.get_publish_progress.return_value = {"status": "SUCCESS"}
    return m


@pytest.fixture
def fake_device_service():
    """Fake DeviceService — 验证 report_device_alive / _mark_service_start_failed 是否被调。"""
    m = MagicMock()
    return m


def test_poll_success_triggers_report_device_alive(fake_baas, fake_device_service):
    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )

    poller.start(publish_id="pub-001", device_id="dev-001", binding_id=42)

    # wait for thread to finish (small budget)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if fake_device_service.report_device_alive.called:
            break
        time.sleep(0.02)

    fake_device_service.report_device_alive.assert_called_once_with(
        device_id="dev-001", token="", skip_token_check=True
    )
    fake_device_service._mark_service_start_failed.assert_not_called()


def test_poll_holds_success_with_unfinished_stage(fake_baas, fake_device_service):
    """A SUCCESS whose stage view is unfinished must not report the device alive.

    The poller keeps waiting and the loop timeout then marks the start
    failed explicitly, instead of faking a PENDING→ACTIVE on a publish that
    delivered nothing.
    """
    fake_baas.get_publish_progress.return_value = {
        "status": "SUCCESS",
        "current_stage": "PROD_FIRST_BATCH",
        "stages": [
            {
                "stage": "PROD_FIRST_BATCH",
                "status": "PENDING",
                "batches_completed": 0,
                "batches_total": 1,
                "devices_processed": 1,
                "devices_total": 1,
            }
        ],
        "replica_shortfall": 1,
    }

    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=0.2,
    )
    poller.start(publish_id="pub-004", device_id="dev-004", binding_id=44)

    # The poller thread keeps re-reading progress until the loop timeout,
    # then marks the start failed explicitly.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if fake_device_service._mark_service_start_failed.called:
            break
        time.sleep(0.02)
    poller.shutdown(timeout_seconds=3.0)

    fake_device_service.report_device_alive.assert_not_called()
    fake_device_service._mark_service_start_failed.assert_called_once()
    call_kwargs = fake_device_service._mark_service_start_failed.call_args.kwargs
    assert call_kwargs["binding_id"] == 44
    assert "timeout" in call_kwargs["error"]


def test_poll_failed_marks_service_start_failed(fake_baas, fake_device_service):
    fake_baas.get_publish_progress.return_value = {"status": "FAILED"}

    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )
    poller.start(publish_id="pub-002", device_id="dev-002", binding_id=43)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if fake_device_service._mark_service_start_failed.called:
            break
        time.sleep(0.02)

    fake_device_service._mark_service_start_failed.assert_called_once()
    call_kwargs = fake_device_service._mark_service_start_failed.call_args.kwargs
    assert call_kwargs["binding_id"] == 43
    assert "FAILED" in call_kwargs["error"]
    fake_device_service.report_device_alive.assert_not_called()


def test_poll_timeout_marks_service_start_failed(fake_baas, fake_device_service):
    fake_baas.get_publish_progress.return_value = {"status": "PENDING"}

    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=0.05,  # 极短超时
    )
    poller.start(publish_id="pub-003", device_id="dev-003", binding_id=44)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if fake_device_service._mark_service_start_failed.called:
            break
        time.sleep(0.02)

    fake_device_service._mark_service_start_failed.assert_called_once()
    assert "timeout" in fake_device_service._mark_service_start_failed.call_args.kwargs["error"].lower()


def test_poll_progress_exception_retries(fake_baas, fake_device_service):
    """get_publish_progress 抛异常时继续下一轮，最终 SUCCESS。"""
    fake_baas.get_publish_progress.side_effect = [
        RuntimeError("transient network error"),
        {"status": "SUCCESS"},
    ]

    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )
    poller.start(publish_id="pub-004", device_id="dev-004", binding_id=45)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if fake_device_service.report_device_alive.called:
            break
        time.sleep(0.02)

    fake_device_service.report_device_alive.assert_called_once()
    assert fake_baas.get_publish_progress.call_count == 2  # 第一次抛、第二次成功


def test_poll_success_with_alive_failure_calls_fallback(fake_baas, fake_device_service):
    """report_device_alive 失败时调用 _mark_alive_active_fallback。"""
    fake_device_service.report_device_alive.side_effect = RuntimeError("alive boom")

    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )
    poller.start(publish_id="pub-005", device_id="dev-005", binding_id=46)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if fake_device_service._mark_alive_active_fallback.called:
            break
        time.sleep(0.02)

    fake_device_service._mark_alive_active_fallback.assert_called_once_with(binding_id=46)


def test_poll_multiple_pending_then_success_calls_alive_once(fake_baas, fake_device_service):
    fake_baas.get_publish_progress.side_effect = [
        {"status": "PENDING"},
        {"status": "PENDING"},
        {"status": "SUCCESS"},
    ]
    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )
    poller.start(publish_id="pub-006", device_id="dev-006", binding_id=47)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if fake_device_service.report_device_alive.called:
            break
        time.sleep(0.02)

    assert fake_device_service.report_device_alive.call_count == 1
    assert fake_baas.get_publish_progress.call_count == 3


def test_shutdown_interrupts_sleep_and_waits_for_the_poller_thread(
    fake_baas, fake_device_service
):
    provider_called = threading.Event()

    def device_service_provider():
        provider_called.set()
        return fake_device_service

    fake_baas.get_publish_progress.return_value = {"status": "PENDING"}
    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=device_service_provider,
        poll_interval_seconds=60,
        poll_timeout_seconds=180,
    )

    poller.start(publish_id="pub-shutdown", device_id="dev-shutdown", binding_id=48)
    assert provider_called.wait(timeout=1)

    assert poller.shutdown(timeout_seconds=1) is True
    fake_baas.get_publish_progress.assert_not_called()
    fake_device_service.report_device_alive.assert_not_called()
    fake_device_service._mark_service_start_failed.assert_not_called()


def test_shutdown_during_progress_check_skips_device_database_work(
    fake_baas, fake_device_service
):
    progress_started = threading.Event()
    release_progress = threading.Event()

    def get_publish_progress(_publish_id):
        progress_started.set()
        assert release_progress.wait(timeout=1)
        return {"status": "SUCCESS"}

    fake_baas.get_publish_progress.side_effect = get_publish_progress
    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0,
        poll_timeout_seconds=1.0,
    )
    poller.start(publish_id="pub-in-flight", device_id="dev-in-flight", binding_id=49)
    assert progress_started.wait(timeout=1)

    shutdown_result = []
    shutdown_thread = threading.Thread(
        target=lambda: shutdown_result.append(poller.shutdown(timeout_seconds=1))
    )
    shutdown_thread.start()
    release_progress.set()
    shutdown_thread.join(timeout=1)

    assert shutdown_result == [True]
    fake_device_service.report_device_alive.assert_not_called()
    fake_device_service._mark_service_start_failed.assert_not_called()


def test_start_rejects_work_after_shutdown(fake_baas, fake_device_service):
    poller = BaasPublishPoller(
        baas_service=fake_baas,
        device_service_provider=lambda: fake_device_service,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )
    assert poller.shutdown(timeout_seconds=1) is True

    with pytest.raises(RuntimeError, match="shut down"):
        poller.start(publish_id="pub-late", device_id="dev-late", binding_id=50)
