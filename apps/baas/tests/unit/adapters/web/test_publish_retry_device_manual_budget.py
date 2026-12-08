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
    svc._publish_record_repo.try_claim_manual_retry.return_value = True
    svc._device_service.prepare_for_reprovision.return_value = True
    svc._device_service.update_device = AsyncMock(
        return_value=MagicMock(
            operation_outcome=DeviceOperationOutcome.PROVISION_FAILED
        )
    )


@pytest.fixture
def client():
    svc = _make_service()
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

    def test_failed_attempt_does_not_finalise_the_record(self, client):
        tc, svc = client
        _wire_retry_device(svc)

        with _patch_env():
            resp = tc.post(_url(), params={"tenant": "team_claw"}, json=_body())

        assert resp.status_code == 200, resp.text
        svc._publish_record_repo.update_result.assert_not_called()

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
