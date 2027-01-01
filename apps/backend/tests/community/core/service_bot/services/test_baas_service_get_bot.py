"""Tests for ``BaasService.get_bot`` — BaaS bot detail / status query.

Covers the transient-error contract added to align ``get_bot`` with
``get_ws_info`` / ``get_http_info`` (PR #5857): a gateway / BaaS 5xx —
including an HTML-from-gateway 502 burst — must surface as a retryable
``BaasTransientServiceError`` logged at WARNING (no raw body), so a
self-healing gateway blip is not reported as an ERROR-level alert.
A 404 keeps the honored ``RELEASED`` fallback.
"""
from __future__ import annotations

import logging
from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
    NoopStoragePolicy,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    BaasService,
    BaasServiceError,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasTransientServiceError,
)
from agentclaw.community.plugins.local.http_client import LocalHttpClient


@pytest.fixture
def http():
    return LocalHttpClient(base_url="http://baas.fake")


@pytest.fixture
def baas_service(http):
    return BaasService(
        deploy_composer=ManagedDeployConfigComposer(
            storage_path=MagicMock(),
            sandbox_registry=MagicMock(),
            bot_repo=MagicMock(),
            storage_policy=NoopStoragePolicy(),
        ),
        startup_script_reader=MagicMock(**{"get_body.return_value": ""}),
        baas_api_base="http://baas.fake",
        tenant="team_claw",
        template_uuid="tpl",
        bot_repo=MagicMock(),
        bot_publish_repo=MagicMock(),
        system_config_service=MagicMock(),
        storage_path=MagicMock(),
        device_binding_repo=MagicMock(),
        default_ttl_minutes=10080,
        sandbox_registry=MagicMock(),
        http_client=http,
        general_http_client=LocalHttpClient(base_url=""),
        secret_resolver=MagicMock(),
        common_whitelist_service=MagicMock(),
        outbound_rule_provider=MagicMock(),
    )


def _ok(data: dict) -> MagicMock:
    r = MagicMock()
    r.raise_for_status.return_value = None
    r.json.return_value = {"code": 0, "data": data}
    return r


def _err_resp(status_code: int, text: str = "") -> MagicMock:
    """Simulate a BaaS HTTP error response whose ``raise_for_status`` throws."""
    response = httpx.Response(
        status_code=status_code,
        text=text,
        request=httpx.Request("GET", "http://baas.fake/api/v1/bots/bot-uuid-001"),
    )
    err = httpx.HTTPStatusError(
        message=f"{status_code}",
        request=response.request,
        response=response,
    )
    r = MagicMock()
    r.status_code = status_code
    r.text = text
    r.raise_for_status.side_effect = err
    return r


def test_get_bot_happy_path(baas_service, http):
    """200 OK with valid data -> returns the BaaS ``data`` payload."""
    http.set_response("get", _ok({"bot_uuid": "bot-uuid-001", "status": "RUNNING", "devices": []}))

    result = baas_service.get_bot("bot-uuid-001")

    assert result["bot_uuid"] == "bot-uuid-001"
    assert http.calls_to("get")[0].args[0] == "/api/v1/bots/bot-uuid-001"


def test_get_bot_404_falls_back_to_released(baas_service, http, caplog):
    http.set_response("get", _err_resp(404))

    with caplog.at_level(logging.INFO):
        result = baas_service.get_bot("bot-uuid-001")

    assert result == {"status": "RELEASED"}
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_get_bot_502_html_burst_is_transient_and_not_error_logged(
    baas_service, http, caplog
):
    """A 502 HTML-from-gateway burst is a transient upstream outage.

    It must raise ``BaasTransientServiceError`` (retryable), log at WARNING —
    not ERROR, which would trip an error-level alert — and never embed the
    raw HTML in the public error message.
    """
    html_payload = "<!DOCTYPE html><html><body>502 Bad Gateway</body></html>"
    http.set_response("get", _err_resp(502, html_payload))

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasTransientServiceError, match="502") as caught:
            baas_service.get_bot("bot-uuid-001")

    assert caught.value.__cause__ is not None
    # No raw HTML leaks into the raised message.
    assert "<!DOCTYPE" not in str(caught.value)
    assert "<html>" not in str(caught.value)
    # Logged at WARNING (transient), not ERROR — the alert-severity regression.
    assert any(
        r.levelno == logging.WARNING and "transient" in r.getMessage()
        for r in caplog.records
    )
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)
    # The gateway HTML body is not echoed into the log line.
    assert "<!DOCTYPE" not in caplog.text


def test_get_bot_503_is_transient(baas_service, http, caplog):
    http.set_response("get", _err_resp(503, "service unavailable"))

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasTransientServiceError, match="503"):
            baas_service.get_bot("bot-uuid-001")

    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_get_bot_4xx_keeps_sanitized_baas_service_error(baas_service, http, caplog):
    """A non-404 4xx is a real BaaS decision, not transient: keep BaasServiceError."""
    http.set_response("get", _err_resp(400, "invalid bot uuid"))

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasServiceError) as caught:
            baas_service.get_bot("bot-uuid-001")

    assert not isinstance(caught.value, BaasTransientServiceError)


def test_get_bot_transport_failure_is_transient(baas_service, caplog):
    """httpx transport error (connect / read timeout) → BaasTransientServiceError."""
    baas_service._http = MagicMock()
    baas_service._http.get.side_effect = httpx.ReadTimeout("get_bot slow")

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasTransientServiceError) as caught:
            baas_service.get_bot("bot-uuid-001")

    assert isinstance(caught.value.__cause__, httpx.ReadTimeout)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_get_bot_connect_error_is_transient(baas_service):
    baas_service._http = MagicMock()
    baas_service._http.get.side_effect = httpx.ConnectError("baas offline")

    with pytest.raises(BaasTransientServiceError):
        baas_service.get_bot("bot-uuid-001")


def test_get_bot_log_response_false_5xx_is_sanitized(baas_service, http, caplog):
    """log_response=False on a 5xx takes the redacted branch.

    The caller opts out of provider bodies, so a 502 must not raise the
    transient-style detail nor embed the raw status / HTML: it raises a
    plain ``BaasServiceError`` with a redacted message, suppresses the cause,
    and logs only the redacted ``event=baas.get_bot.failed`` line at WARNING.
    """
    html_payload = "<!DOCTYPE html><html><body>502 Bad Gateway</body></html>"
    http.set_response("get", _err_resp(502, html_payload))

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasServiceError) as caught:
            baas_service.get_bot("bot-uuid-001", log_response=False)

    # Redacted branch, not the transient detail path.
    assert not isinstance(caught.value, BaasTransientServiceError)
    assert caught.value.__cause__ is None
    # No raw status, HTML, or body leaks into the raised message.
    assert str(caught.value) == "BaaS bot health query failed"
    assert "502" not in str(caught.value)
    assert "<!DOCTYPE" not in str(caught.value)
    # Only the redacted WARNING event line, never an ERROR record.
    assert any(
        r.levelno == logging.WARNING and "event=baas.get_bot.failed" in r.getMessage()
        for r in caplog.records
    )
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)
    # The gateway HTML body is not echoed into the log line.
    assert "<!DOCTYPE" not in caplog.text


def test_get_bot_log_response_false_transport_is_sanitized(baas_service, caplog):
    """log_response=False on a transport failure takes the redacted branch.

    A connect / read timeout under ``log_response=False`` must raise a plain
    ``BaasServiceError`` with a redacted message (no transport error type or
    detail), suppress the cause, and log only the redacted WARNING event line.
    """
    baas_service._http = MagicMock()
    baas_service._http.get.side_effect = httpx.ReadTimeout("get_bot slow")

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasServiceError) as caught:
            baas_service.get_bot("bot-uuid-001", log_response=False)

    assert not isinstance(caught.value, BaasTransientServiceError)
    assert caught.value.__cause__ is None
    assert str(caught.value) == "BaaS bot health query failed"
    # No transport error type detail leaks into the raised message.
    assert "ReadTimeout" not in str(caught.value)
    assert "get_bot slow" not in str(caught.value)
    assert any(
        r.levelno == logging.WARNING and "event=baas.get_bot.failed" in r.getMessage()
        for r in caplog.records
    )
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_get_bot_500_non_html_body_not_logged(baas_service, http, caplog):
    """A non-HTML 5xx body is not logged any more than an HTML one.

    The 5xx branch logs only ``status`` + ``is_html`` flag and never the raw
    response body, so a 500 with a non-HTML JSON body must not surface in the
    log line or the raised message, while still classifying as transient at
    WARNING (no ERROR). The redaction is body-agnostic, so anything in the
    upstream body — diagnostic markers or otherwise — stays out of the log.
    """
    gateway_body = (
        '{"trace_tag":"trace-bb-3322-cc","detail":"upstream-blip-9X","repeat":3}'
    )
    http.set_response("get", _err_resp(500, gateway_body))

    with caplog.at_level(logging.INFO):
        with pytest.raises(BaasTransientServiceError, match="500") as caught:
            baas_service.get_bot("bot-uuid-001")

    # No raw body content leaks into the raised message.
    assert "upstream-blip-9X" not in str(caught.value)
    assert "trace-bb-3322-cc" not in str(caught.value)
    # No raw body content is echoed into the log line.
    assert "upstream-blip-9X" not in caplog.text
    assert "trace-bb-3322-cc" not in caplog.text
    # Logged at WARNING (transient), never ERROR.
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


def test_get_bot_transient_is_caught_by_base_error_handler(baas_service, http, caplog):
    """Legacy ``except BaasServiceError`` callers still catch the new subclass.

    ``BaasTransientServiceError`` subclasses ``BaasServiceError``, so an
    existing call site that handles the generic error keeps working unchanged
    when a gateway 5xx now resolves to the transient type — caller compatibility.
    """
    http.set_response("get", _err_resp(502, "<html>502 Bad Gateway</html>"))

    with caplog.at_level(logging.INFO):
        caught: BaasServiceError | None = None
        try:
            baas_service.get_bot("bot-uuid-001")
        except BaasServiceError as exc:  # legacy generic handler, unchanged.
            caught = exc

    assert isinstance(caught, BaasTransientServiceError)
    assert isinstance(caught, BaasServiceError)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)

