"""Contract tests for the device skip endpoints.

Pins route precedence: `devices/skip-failed` must not be captured by
`devices/{device_uuid}/skip`, and `reason` must be mandatory.
"""

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from secbaas.community.adapters.web.routers.bot_service.publish_router import (
    router,
)
from tests.unit.adapters.web.conftest import iter_api_routes

VALID_REQUEST_ID = "487ec32cf90b424195f6786651ac1ba5"


@pytest.fixture
def svc():
    return AsyncMock()


@pytest.fixture
def client(svc):
    app = FastAPI()
    app.include_router(router)
    for route in iter_api_routes(app):
        for dep in route.dependant.dependencies:
            app.dependency_overrides[dep.call] = lambda: svc
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc


def _bulk_url(publish_id: int = 105597) -> str:
    return f"/api/v1/publishes/{publish_id}/devices/skip-failed"


def _one_url(publish_id: int = 105597, device_uuid: str = "DEVICE-abc") -> str:
    return f"/api/v1/publishes/{publish_id}/devices/{device_uuid}/skip"


def _body(**overrides) -> dict:
    payload = {
        "operator": "langlang.cai",
        "request_id": VALID_REQUEST_ID,
        "reason": "ARCA template broken",
    }
    payload.update(overrides)
    return payload


class TestSkipSingle:
    def test_success(self, client, svc):
        svc.skip_device.return_value = {
            "publish_id": 105597,
            "device_uuid": "DEVICE-abc",
            "record_id": 107744,
            "already_skipped": False,
            "reason": "ARCA template broken",
        }

        resp = client.post(_one_url(), params={"tenant": "t"}, json=_body())

        assert resp.status_code == 200
        assert resp.json()["data"]["already_skipped"] is False
        kwargs = svc.skip_device.call_args.kwargs
        assert kwargs["device_uuid"] == "DEVICE-abc"
        assert kwargs["reason"] == "ARCA template broken"

    @pytest.mark.parametrize(
        "error, status, code",
        [
            ("PUBLISH_NOT_FOUND: x", 404, "PUBLISH_NOT_FOUND"),
            ("DEVICE_NOT_IN_PUBLISH: x", 404, "DEVICE_NOT_IN_PUBLISH"),
            ("PUBLISH_TERMINAL: is SUCCESS", 409, "PUBLISH_TERMINAL"),
            ("RECORD_NOT_FAILED: is SUCCESS", 409, "RECORD_NOT_FAILED"),
        ],
    )
    def test_errors(self, client, svc, error, status, code):
        svc.skip_device.side_effect = ValueError(error)
        resp = client.post(_one_url(), params={"tenant": "t"}, json=_body())
        assert resp.status_code == status
        assert resp.json()["detail"]["error_code"] == code

    def test_unmapped_error_re_raises(self, client, svc):
        svc.skip_device.side_effect = ValueError("SOMETHING_ELSE: boom")
        resp = client.post(_one_url(), params={"tenant": "t"}, json=_body())
        assert resp.status_code == 500


class TestSkipBulk:
    def test_success(self, client, svc):
        svc.skip_failed_devices.return_value = {
            "publish_id": 105597,
            "requested": 2,
            "skipped_count": 2,
            "failed_count": 0,
            "skipped": [],
            "failed": [],
        }

        resp = client.post(_bulk_url(), params={"tenant": "t"}, json=_body())

        assert resp.status_code == 200
        assert resp.json()["data"]["skipped_count"] == 2
        svc.skip_failed_devices.assert_awaited_once()

    def test_bulk_route_not_shadowed(self, client, svc):
        svc.skip_failed_devices.return_value = {"skipped_count": 0}

        resp = client.post(_bulk_url(), params={"tenant": "t"}, json=_body())

        assert resp.status_code == 200
        svc.skip_failed_devices.assert_awaited_once()
        svc.skip_device.assert_not_awaited()


class TestValidation:
    def test_reason_required(self, client, svc):
        payload = _body()
        payload.pop("reason")

        resp = client.post(_bulk_url(), params={"tenant": "t"}, json=payload)

        assert resp.status_code == 422
        svc.skip_failed_devices.assert_not_awaited()

    def test_reason_not_blank(self, client, svc):
        resp = client.post(_bulk_url(), params={"tenant": "t"}, json=_body(reason=""))
        assert resp.status_code == 422
        svc.skip_failed_devices.assert_not_awaited()

    def test_unmapped_error_re_raises(self, client, svc):
        svc.skip_failed_devices.side_effect = ValueError("SOMETHING_ELSE: boom")
        resp = client.post(_bulk_url(), params={"tenant": "t"}, json=_body())
        assert resp.status_code == 500
