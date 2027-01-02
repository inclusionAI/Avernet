"""Tests for DeviceCreationError availability/severity classification.

Covers the log-severity policy that backs the webserver exception handler:
expected device-availability states (machine registered but momentarily
disconnected from its mng daemon) keep a 5xx HTTP status to clients but
must be logged at WARNING (not ERROR) so a normal machine lifecycle does
not pollute error-level health monitoring.

These tests import only :mod:`secbaas.community.api.device_manage`, which
has no FastAPI router / DI container transitive imports, so the severity
classification can be exercised without the full application environment.
The webserver handler wiring itself is covered by
``adapters/web/test_app.py``.
"""

import pytest

from secbaas.community.api.device_manage import (
    DEVICE_CREATION_ERROR_AVAILABILITY_CODES,
    DEVICE_CREATION_ERROR_TO_HTTP_STATUS,
    DeviceCreationError,
    device_creation_error_is_availability_state,
)


class TestDeviceCreationErrorAvailabilityCodes:
    """The set of codes treated as expected device-availability states."""

    def test_exact_membership(self):
        assert DEVICE_CREATION_ERROR_AVAILABILITY_CODES == frozenset(
            {"MACHINE_OFFLINE", "MACHINE_NOT_CONNECTED"}
        )

    def test_availability_codes_keep_5xx_http_status(self):
        """Availability states must remain 5xx (502) to clients."""
        for code in DEVICE_CREATION_ERROR_AVAILABILITY_CODES:
            assert DEVICE_CREATION_ERROR_TO_HTTP_STATUS[code] == 502, code

    def test_availability_codes_are_mapped(self):
        """No orphan code: every availability code has an HTTP status entry."""
        assert DEVICE_CREATION_ERROR_AVAILABILITY_CODES <= set(
            DEVICE_CREATION_ERROR_TO_HTTP_STATUS.keys()
        )


class TestDeviceCreationErrorIsAvailabilityState:
    """``device_creation_error_is_availability_state`` predicate."""

    @pytest.mark.parametrize(  # noqa: PT006 - intentional shared list
        "code",
        ["MACHINE_OFFLINE", "MACHINE_NOT_CONNECTED"],
    )
    def test_availability_codes_are_true(self, code):
        assert device_creation_error_is_availability_state(code) is True

    @pytest.mark.parametrize(  # noqa: PT006 - intentional shared list
        "code",
        [
            "COMMAND_FAILED",  # genuine 5xx server fault
            "CREATION_FAILED",
            "QUERY_FAILED",
            "INVALID_RESPONSE",
            "BAD_GATEWAY",  # 502 but a gateway/setup fault, not device state
            "RELAY_TIMEOUT",
            "WORKER_OFFLINE",
            "MACHINE_NOT_FOUND",  # 4xx
            "INVALID_PARAMS",
        ],
    )
    def test_non_availability_codes_are_false(self, code):
        assert device_creation_error_is_availability_state(code) is False

    def test_unknown_code_is_false(self):
        assert device_creation_error_is_availability_state("UNKNOWN_CODE_X") is False


class TestDeviceCreationErrorConstruction:
    """The error object still carries the code for handler logging/formatting."""

    def test_carries_error_code_and_message(self):
        err = DeviceCreationError(
            error_code="MACHINE_OFFLINE",
            message="Machine m1 is OFFLINE",
        )
        assert err.error_code == "MACHINE_OFFLINE"
        assert err.message == "Machine m1 is OFFLINE"
        assert device_creation_error_is_availability_state(err.error_code) is True
