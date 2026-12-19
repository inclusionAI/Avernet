"""BCN's mounted contract, checked with the focused Channel test suite too."""

import pytest

from agentclaw.community.adapters.http.openapi_v1.admission import ADMISSION, AdmissionMode
from agentclaw.community.adapters.http.openapi_v1.authorization import (
    AUTHORIZATION,
    Check,
    EDIT_LOCK,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from tests.community.adapters.http.openapi_v1.conftest import public_document


_BASE = "/openapi/v1/bots/{bot_id}/channels/bcn-bindings"


@pytest.mark.parametrize(
    ("method", "path", "status", "rule"),
    [
        ("get", _BASE, "200", Check(PermissionLevel.MEMBER)),
        ("post", _BASE, "201", Check(PermissionLevel.ADMIN, EDIT_LOCK)),
        ("delete", _BASE + "/{binding_id}", "200", Check(PermissionLevel.ADMIN, EDIT_LOCK)),
    ],
)
def test_mounted_bcn_operations_keep_owner_addressing_and_human_guards(method, path, status, rule):
    operation = public_document()["paths"][path][method]
    params = {
        item["name"]: item
        for item in operation["parameters"]
        if item["in"] == "query"
    }
    assert {"owner_id", "user_id"} <= params.keys()
    assert not params["owner_id"].get("required", False)
    assert "stage" not in params
    assert status in operation["responses"]
    assert AUTHORIZATION[(method.upper(), path)] == rule
    assert ADMISSION[(method.upper(), path)] is AdmissionMode.REFUSED
    if rule.edit_lock is EDIT_LOCK:
        assert "423" in operation["responses"]


def test_bcn_credentials_are_write_only_and_not_top_level_response_fields():
    schemas = public_document()["components"]["schemas"]
    request = schemas["BcnBindingCreate"]["properties"]
    assert request["client_secret"]["writeOnly"] is True
    assert "client_secret" not in schemas["BcnBindingResponse"]["properties"]
