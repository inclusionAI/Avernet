"""A leaked ``BaasServiceError`` surfaces as an enveloped 502, not an unhandled 500.

Background: the device-adapter transport wraps every BaaS ``/http-info`` /
``invoke_http`` call in ``except BaasServiceError`` and re-classifies it as a
``ValueError`` -> relay ``EngineUpstreamError`` (502). That translation is the
contract; a raw ``BaasServiceError`` leaf should never escape. When one still
slips through (observed online as ``[Unhandled exception]
BaasTransientServiceError on POST /openapi/v1/bots/{bot_id}/sessions``), the
public-error mapping table closes the class so the client gets the same
enveloped 502 instead of a bare 500 ``Internal Server Error`` with no envelope.
"""

from __future__ import annotations

from fastapi import Request

from agentclaw.community.adapters.http.openapi_v1.responses import mapped_error_response
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
    BaasServiceError,
    BaasTransientServiceError,
)


def _request() -> Request:
    # ``mapped_error_response`` only reads the trace id, so a minimal scope
    # suffices — same shape the sibling cron error-status test uses.
    return Request({"type": "http", "headers": []})


def test_transient_baas_error_maps_to_engine_service_502():
    response = mapped_error_response(
        BaasTransientServiceError(
            "BaaS HTTP connection resolution unavailable: 503 /internal-detail"
        ),
        _request(),
    )
    assert response is not None
    assert response.status_code == 502
    assert b"Engine service error" in response.body
    # Fixed-message envelope: no upstream detail leaks through.
    assert b"/internal-detail" not in response.body
    assert b"503" not in response.body


def test_base_baas_service_error_maps_to_engine_service_502():
    response = mapped_error_response(BaasServiceError("boom"), _request())
    assert response is not None
    assert response.status_code == 502
    assert b"Engine service error" in response.body
    assert b"boom" not in response.body


def test_baas_no_active_devices_error_falls_to_502_backstop():
    # No BaaS leaf has a more specific mapping in the table, so the base-class
    # backstop answers for every subclass rather than a bare 500.
    response = mapped_error_response(
        BaasNoActiveDevicesError(status_code=503), _request()
    )
    assert response is not None
    assert response.status_code == 502
    assert b"Engine service error" in response.body
