"""Tests for the unmapped-status defaults on the no-5xx path (ADR-0020).

Both status lookups carry a ``500`` fallback for codes the tables do not
recognise. After ADR-0020 those fallbacks must still produce a ``400``, because
the default is a runtime value rather than a literal at the raise site.
"""

import asyncio

from secbaas.community.adapters.web.errors import (
    client_error_from_server_condition,
)
from secbaas.community.adapters.web.routers.paas_service.paas_facade_router import (
    ERROR_CODE_TO_HTTP_STATUS,
    _handle_facade_exception,
)
from secbaas.community.api.device_manage import (
    DEVICE_CREATION_ERROR_TO_HTTP_STATUS,
    DeviceCreationError,
    DeviceFacadeException,
    ErrorCode,
    PaasError,
)


def test_paas_facade_unmapped_code_defaults_to_400() -> None:
    """``ERROR_CODE_TO_HTTP_STATUS.get(code, 500)`` must not leak a 5xx."""
    exc = DeviceFacadeException(
        operation="create_device",
        platform_type="ARCA",
        template_id=1,
        paas_device_id="dev",
        original_error=PaasError(ErrorCode.PLATFORM_ERROR, "boom"),
    )
    # PLATFORM_ERROR is a real ErrorCode member that the table does not map,
    # so .get() falls back to its 500 default.
    assert ErrorCode.PLATFORM_ERROR not in ERROR_CODE_TO_HTTP_STATUS

    http_exc = _handle_facade_exception(exc)

    assert http_exc.status_code == 400
    # The raw table still holds the historical 5xx default; the helper clamps it.
    assert ERROR_CODE_TO_HTTP_STATUS.get(ErrorCode.PLATFORM_ERROR, 500) == 500


def test_device_creation_unmapped_code_defaults_to_400() -> None:
    """The DeviceCreationError handler clamps its unmapped default to 400."""
    from secbaas.community.adapters.web.app import create_app

    app = create_app()
    handler = app.exception_handlers[DeviceCreationError]

    error = DeviceCreationError("TOTALLY_UNKNOWN_CODE", "boom")
    request = type("R", (), {"url": type("U", (), {"path": "/x"})()})()

    response = asyncio.run(handler(request, error))

    assert response.status_code == 400
    assert "TOTALLY_UNKNOWN_CODE" not in DEVICE_CREATION_ERROR_TO_HTTP_STATUS


def test_helper_clamps_the_literal_default_value() -> None:
    """The literal fallback itself is a 5xx and is clamped by the helper."""
    assert client_error_from_server_condition(500) == 400
