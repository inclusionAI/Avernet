"""Failed-device retry uses a fixed tenant-scoped BaaS workflow boundary."""
from unittest.mock import patch

import httpx
import pytest

from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError
from tests.community.core.service_bot.services.test_baas_service_restart_devices import _make_service


def result():
    return {"publish_id": 81, "requested": 2, "accepted_count": 1, "skipped_count": 1,
            "accepted": [{"record_id": 5, "device_uuid": "DEVICE-a", "publish_manual_retry_count": 1}],
            "skipped": [{"record_id": 6, "device_uuid": "DEVICE-b", "error_code": "MANUAL_RETRY_EXHAUSTED", "message": "budget exhausted"}],
            "max_manual_retries": 3}


def test_retry_sends_trusted_operator_and_tenant_and_preserves_partial_result():
    service, http = _make_service()
    http.set_response("post", httpx.Response(200, json={"code": 0, "data": result()},
                                            request=httpx.Request("POST", "http://baas.test")))
    with patch("agentclaw.community.core.service_bot.services.baas_service.logger") as logger:
        assert service.retry_failed_publish_devices(81, operator="staff-1") == result()
    call = http.calls_to("post")[0]
    assert call.args == ("/api/v1/publishes/81/devices/retry-failed",)
    assert call.kwargs["params"] == {"tenant": "tnt"}
    assert call.kwargs["json"] == {"operator": "staff-1", "max_manual_retries": 3}
    logs = str(logger.method_calls)
    assert "baas.device_retry.request" in logs
    assert "baas.device_retry.success" in logs
    assert "DEVICE-a" in logs


@pytest.mark.parametrize("status,code", [(404, 404), (409, 409), (500, 502)])
def test_retry_maps_http_failure_without_logging_headers_or_raw_body(status, code):
    service, http = _make_service()
    response = httpx.Response(status, request=httpx.Request("POST", "http://baas.test", headers={"Authorization": "Bearer never-log"}),
                              json={"detail": {"error_code": "PUBLISH_TERMINAL", "message": "cannot retry", "token": "never-log"}})
    http.set_response("post", response)
    with patch("agentclaw.community.core.service_bot.services.baas_service.logger") as logger:
        with pytest.raises(BaasServiceError) as error:
            service.retry_failed_publish_devices(81, operator="staff-1")
    assert error.value.status_code == code
    if status in (404, 409):
        assert str(error.value) == "PUBLISH_TERMINAL: cannot retry"
        assert "PUBLISH_TERMINAL" in str(logger.method_calls)
    logs = str(logger.method_calls)
    assert "baas.device_retry.failure" in logs
    assert "never-log" not in logs
    assert len(http.calls_to("post")) == 1


@pytest.mark.parametrize("body", [{"code": 1, "message": "failed"}, {"code": 0, "data": []}, [1]])
def test_retry_rejects_invalid_envelopes(body):
    service, http = _make_service()
    http.set_response("post", httpx.Response(200, request=httpx.Request("POST", "http://baas.test"), json=body))
    with pytest.raises(BaasServiceError):
        service.retry_failed_publish_devices(81, operator="staff-1")
