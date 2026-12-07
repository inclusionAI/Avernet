"""Tests for the outbound no-5xx status policy (ADR-0020)."""

import pytest

from secbaas.community.adapters.web.errors import (
    SERVER_CONDITION_STATUS,
    client_error_from_server_condition,
)


@pytest.mark.parametrize("status_code", [500, 501, 502, 503, 504, 599])
def test_server_condition_status_becomes_400(status_code: int) -> None:
    assert client_error_from_server_condition(status_code) == 400


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 409, 422, 429])
def test_client_statuses_pass_through(status_code: int) -> None:
    assert client_error_from_server_condition(status_code) == status_code


@pytest.mark.parametrize("status_code", [200, 201, 204])
def test_success_statuses_pass_through(status_code: int) -> None:
    assert client_error_from_server_condition(status_code) == status_code


def test_server_condition_status_is_400() -> None:
    assert SERVER_CONDITION_STATUS == 400
