"""HTTP coverage for the allowlist operator surface."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.auth.dependencies import require_operator
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.ops.default_skill_allowlist_router import router
from agentclaw.community.api.default_skill_allowlist_ops import (
    AllowlistEdit,
    DefaultSkillAllowlistOpsError,
    DefaultSkillAllowlistOpsProtocol,
)


ROOT = "/api/ops/default-skill-allowlist"


@pytest.fixture
def http():
    service = MagicMock(spec=DefaultSkillAllowlistOpsProtocol)
    app = FastAPI()
    app.include_router(router)
    injector = Injector()
    injector.binder.bind(DefaultSkillAllowlistOpsProtocol, to=service)
    attach_injector(app, injector)
    return TestClient(app), service, app


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", ROOT, None),
        ("PUT", ROOT + "/7", {"staff_ids": [], "expected_revision": 0}),
        ("PATCH", ROOT + "/7/staffs", {"expected_revision": 0}),
        ("DELETE", ROOT + "/7?expected_revision=0", None),
    ],
)
def test_each_route_requires_operator(http, method, path, body):
    client, service, app = http

    def reject_operator():
        raise HTTPException(403, "operator required")

    app.dependency_overrides[require_operator] = reject_operator
    assert client.request(method, path, json=body).status_code == 403
    service.list_rules.assert_not_called()
    service.edit.assert_not_called()


def _operator():
    return AuthenticatedUser(id="login", staffId="1234", operatorName="Operator")


def test_routes_forward_staff_actor_and_revision(http):
    client, service, app = http
    app.dependency_overrides[require_operator] = _operator
    service.edit.return_value = service.list_rules.return_value = {
        "revision": 2,
        "enabled": True,
        "rules": [],
    }

    assert client.get(ROOT).json() == {"revision": 2, "enabled": True, "rules": []}
    assert (
        client.put(
            ROOT + "/7",
            json={
                "staff_ids": ["99"],
                "expected_revision": 2,
                "force_existing_default": True,
            },
        ).status_code
        == 200
    )
    service.edit.assert_called_with(
        AllowlistEdit("put", 7, 2, ("99",), force_existing_default=True),
        actor_id="1234",
    )
    assert (
        client.patch(
            ROOT + "/7/staffs",
            json={
                "add_staff_ids": ["22"],
                "remove_staff_ids": ["99"],
                "expected_revision": 3,
            },
        ).status_code
        == 200
    )
    service.edit.assert_called_with(
        AllowlistEdit("patch", 7, 3, ("22",), ("99",)), actor_id="1234"
    )
    assert client.delete(ROOT + "/7?expected_revision=4").status_code == 200
    service.edit.assert_called_with(AllowlistEdit("delete", 7, 4), actor_id="1234")


@pytest.mark.parametrize(
    ("code", "status", "count"),
    [
        ("REVISION_CONFLICT", 409, None),
        ("ALLOWLIST_DISABLED", 409, None),
        ("UNKNOWN_INSTALLATIONS", 409, 2),
        ("EXISTING_DEFAULT_INSTALLATIONS", 409, 3),
        ("LEGACY_CENTER_SKILL", 400, None),
        ("SKILL_NOT_FOUND", 404, None),
    ],
)
def test_operator_errors_map_to_http(http, code, status, count):
    client, service, app = http
    app.dependency_overrides[require_operator] = _operator
    service.edit.side_effect = DefaultSkillAllowlistOpsError(code, affected_bots=count)
    response = client.put(ROOT + "/7", json={"staff_ids": [], "expected_revision": 1})
    assert response.status_code == status
    expected = {"code": code}
    if code == "ALLOWLIST_DISABLED":
        expected["message"] = "Default Skill allowlist configuration is disabled"
    if count is not None:
        expected["affected_bots"] = count
    assert response.json()["detail"] == expected
