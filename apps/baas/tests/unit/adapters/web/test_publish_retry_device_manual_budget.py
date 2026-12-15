"""End-to-end contract for router-driven retry on a zero-auto-budget bot.

``test_publish_retry_device_router.py`` pins the HTTP mapping against an
``AsyncMock`` service, so it cannot see a service-layer budget mistake. This
module wires the *real* ``DefaultPublishService`` (repositories mocked) behind
the route to prove the operator path survives the bot's automatic budget.

Regression: ``_drive_record_attempt`` used to finalise a manual attempt against
``publish_max_retry_times``, so a bot with automatic retry disabled (the
default) got one manual attempt instead of the requested budget.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from secbaas.community.adapters.web.routers.bot_service.publish_router import (
    router,
)
from secbaas.community.api.device_manage import DeviceOperationOutcome
from secbaas.community.core.repository.publish_record import (
    PublishRecordExtraConfig,
)
from tests.unit.adapters.web.conftest import iter_api_routes
from tests.unit.core.service.publish_manage.test_manual_device_retry import (
    _make_record,
    _make_service,
    _patch_env,
)

VALID_REQUEST_ID = "487ec32cf90b424195f6786651ac1ba5"
PUBLISH_ID = 105597
DEVICE_UUID = "DEVICE-abc"


def _url(device_uuid: str = DEVICE_UUID) -> str:
    return f"/api/v1/publishes/{PUBLISH_ID}/devices/{device_uuid}/retry"


def _bulk_url() -> str:
    return f"/api/v1/publishes/{PUBLISH_ID}/devices/retry-failed"


def _body(**overrides) -> dict:
    payload = {"operator": "langlang.cai", "request_id": VALID_REQUEST_ID}
    payload.update(overrides)
    return payload


def _wire_retry_device(svc, *, manual_retry_count: int = 0) -> None:
    """Make the real service accept one retry whose attempt then fails."""
    record = _make_record(publish_id=PUBLISH_ID, device_uuid=DEVICE_UUID)
    svc._publish_repo.get_by_id.return_value = MagicMock(
        id=PUBLISH_ID, publish_type="UPDATE", status="FAILED", extra_config={}
    )
    svc._device_repo.get_by_device_uuid.return_value = MagicMock(
        provider_type="ARCA",
        id=11,
        device_uuid=DEVICE_UUID,
        provider_device_id=None,
    )
    svc._publish_record_repo.get_by_device_id_and_publish_id.return_value = record
    svc._publish_record_repo.get_retry_state.return_value = PublishRecordExtraConfig(
        device_uuid=DEVICE_UUID,
        provider_device_id=None,
        # Automatic retry disabled — the bot default.
        publish_max_retry_times=0,
        publish_retry_count=0,
        publish_manual_retry_count=manual_retry_count,
    )
    svc._publish_repo.claim_failed_update.return_value = True
    svc._device_service.prepare_for_reprovision.return_value = True
    svc._device_service.update_device = AsyncMock(
        return_value=MagicMock(
            operation_outcome=DeviceOperationOutcome.PROVISION_FAILED
        )
    )


@pytest.fixture
def client():
    svc = _make_service()
    svc._publish_record_repo.update_result_if_processing.return_value = True
    svc._publish_record_repo.count_records_by_batch_id.return_value = {"FAILED": 1}
    svc._publish_batch_repo.get_by_id.return_value = MagicMock(
        status="RUNNING", stage="GRAY"
    )
    svc._publish_batch_repo.list_by_publish_id.return_value = []
    app = FastAPI()
    app.include_router(router)
    for route in iter_api_routes(app):
        for dep in route.dependant.dependencies:
            app.dependency_overrides[dep.call] = lambda: svc
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc, svc


class TestRetryDeviceOnZeroAutoBudgetBot:
    def test_manual_retry_is_accepted_not_refused(self, client):
        tc, svc = client
        _wire_retry_device(svc)

        with _patch_env():
            resp = tc.post(_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["result_status"] == "PROCESSING"

    def test_failed_attempt_settles_without_consuming_auto_budget(self, client):
        tc, svc = client
        _wire_retry_device(svc)

        with _patch_env():
            resp = tc.post(_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 200, resp.text
        svc._publish_record_repo.try_claim_retry.assert_not_called()
        svc._publish_repo.claim_failed_update.assert_called_once()
        settled = svc._publish_record_repo.update_result_if_processing.call_args_list
        assert len(settled) == 1
        assert all(call.kwargs["result_status"] == "FAILED" for call in settled)
        assert svc._publish_repo.update_status.call_args.kwargs["status"] == "FAILED"

    def test_exhausted_manual_budget_is_a_409_without_expiry_claim(self, client):
        tc, svc = client
        _wire_retry_device(svc, manual_retry_count=3)

        with _patch_env():
            resp = tc.post(_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["error_code"] == "MANUAL_RETRY_EXHAUSTED"
        assert "expired" not in detail["message"].lower()
        assert "deadline" not in detail["message"].lower()


def _wire_retry_failed(svc, devices: list[tuple[str, int]]) -> None:
    """Wire the bulk path: ``devices`` is (device_uuid, manual_retry_count)."""
    svc._publish_repo.get_by_id.return_value = MagicMock(
        id=PUBLISH_ID, publish_type="UPDATE", status="FAILED", extra_config={}
    )

    records, by_record_id, by_device_id = [], {}, {}
    for index, (device_uuid, manual_retry_count) in enumerate(devices):
        record_id = index + 1
        device_id = index + 101
        rec = _make_record(id=record_id, publish_id=PUBLISH_ID, device_uuid=device_uuid)
        records.append(rec)
        by_record_id[record_id] = PublishRecordExtraConfig(
            device_uuid=device_uuid,
            provider_device_id=None,
            publish_max_retry_times=0,  # automatic retry disabled (bot default)
            publish_retry_count=0,
            publish_manual_retry_count=manual_retry_count,
        )
        by_device_id[device_id] = rec

    svc._publish_record_repo.list_by_publish_id.return_value = records
    svc._publish_record_repo.get_by_device_id_and_publish_id.side_effect = (
        lambda device_id, *a, **kw: by_device_id[device_id]
    )
    svc._publish_record_repo.get_retry_state.side_effect = lambda record_id, *a, **kw: (
        by_record_id[record_id]
    )
    device_ids = {
        device_uuid: device_id
        for device_id, device_uuid in (
            (index + 101, uuid) for index, (uuid, _) in enumerate(devices)
        )
    }
    svc._device_repo.get_by_device_uuid.side_effect = lambda device_uuid, **kw: (
        MagicMock(
            provider_type="ARCA",
            id=device_ids[device_uuid],
            device_uuid=device_uuid,
            provider_device_id=None,
        )
    )
    svc._publish_repo.claim_failed_update.return_value = True
    svc._device_service.prepare_for_reprovision.return_value = True
    svc._device_service.update_device = AsyncMock(
        return_value=MagicMock(
            operation_outcome=DeviceOperationOutcome.PROVISION_FAILED
        )
    )


class TestRetryFailedDevicesOnZeroAutoBudgetBot:
    def test_every_failed_device_is_accepted(self, client):
        tc, svc = client
        _wire_retry_failed(svc, [("DEVICE-a", 0), ("DEVICE-b", 0)])

        with _patch_env():
            resp = tc.post(_bulk_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["accepted_count"] == 2
        assert data["skipped_count"] == 0

    def test_failed_attempts_settle_after_bulk_claim(self, client):
        tc, svc = client
        _wire_retry_failed(svc, [("DEVICE-a", 0), ("DEVICE-b", 1)])

        with _patch_env():
            resp = tc.post(_bulk_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 200, resp.text
        svc._publish_record_repo.try_claim_retry.assert_not_called()
        svc._publish_repo.claim_failed_update.assert_called_once()
        settled = svc._publish_record_repo.update_result_if_processing.call_args_list
        assert len(settled) == 2
        assert all(call.kwargs["result_status"] == "FAILED" for call in settled)
        assert svc._publish_repo.update_status.call_args.kwargs["status"] == "FAILED"

    def test_device_at_manual_cap_is_skipped_not_fatal(self, client):
        """A device at its manual cap is reported skipped; the others proceed."""
        tc, svc = client
        _wire_retry_failed(svc, [("DEVICE-a", 0), ("DEVICE-b", 3)])

        with _patch_env():
            resp = tc.post(_bulk_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["accepted_count"] == 1
        assert data["skipped_count"] == 1
        assert data["skipped"][0]["error_code"] == "MANUAL_RETRY_EXHAUSTED"
        assert "expired" not in data["skipped"][0]["message"].lower()
        assert "deadline" not in data["skipped"][0]["message"].lower()
