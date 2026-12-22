"""Build-rule writes preserve the real public identity and addressed-Bot seam."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector, InstanceProvider, Module

from agentclaw.community.adapters.http.openapi_v1.bots.router_runtime import router
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.api.build_ignore_service import BuildIgnoreServiceProtocol
from agentclaw.community.api.bot_app_grant_service import BotAppGrantServiceProtocol
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.kernel.build_ignore import BuildIgnoreError
from tests.community.adapters.http.openapi_v1.conftest import (
    SeamCollaborators, bind_bot_access_seam, mount_public_error_handlers, user_scoped_client,
)

BOT, OWNER, ENTITY = "ignore-bot", "ignore-owner", "stable-ignore-entity"
URL = f"/openapi/v1/bots/{BOT}/build-ignore"
BODY = {"operation": "add", "path": "workflow/recovery/runtime.sqlite"}


class Bots:
    ambiguous = False
    row = {"id": 7, "bot_id": BOT, "entity_id": ENTITY, "owner_id": OWNER,
           "env": "test", "bot_type": "service", "active_engine": "openclaw"}

    def list_matches_by_legacy_locator(self, bot_id, locator):
        if bot_id != BOT or locator not in {OWNER, ENTITY}:
            return []
        return [self.row, {**self.row, "id": 8, "entity_id": "another-entity"}] if self.ambiguous else [self.row]


class Rules:
    def __init__(self):
        self.calls, self.error = [], None
        self.result = {"success": True, "scope": "build", "bot_id": BOT, "entity_id": ENTITY,
                       "engine_type": "openclaw", "paths": [BODY["path"]], "revision": 1,
                       "changed": True, "request_id": "rule-request"}

    async def query(self, query, actor, *, is_admin):
        raise AssertionError("A change must use the existing write capability")

    async def change(self, command, actor, *, is_admin):
        self.calls.append((command, actor, is_admin))
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def world():
    rules, bots = Rules(), Bots()
    collaborators = SeamCollaborators(PermissionLevel.ADMIN)
    grants = SimpleNamespace(record=None, calls=[])

    def find(**key):
        grants.calls.append(key)
        return grants.record if key == dict(bot_id=BOT, owner_id=OWNER, user_id=OWNER, app_id=17) else None

    grants.find = find

    class Bindings(Module):
        def configure(self, binder):
            binder.bind(BuildIgnoreServiceProtocol, to=InstanceProvider(rules))
            binder.bind(BotAppGrantServiceProtocol, to=InstanceProvider(grants))
            bind_bot_access_seam(binder, bots=bots, collaborators=collaborators)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": OWNER}
    attach_injector(app, Injector([Bindings()]))
    mount_public_error_handlers(app)
    return SimpleNamespace(app=app, client=user_scoped_client(app, OWNER, raise_server_exceptions=False),
                           rules=rules, bots=bots, collaborators=collaborators, grants=grants)


@pytest.mark.parametrize("operation", ["add", "remove"])
def test_add_and_remove_share_existing_service_and_resolved_stable_entity(world, operation):
    response = world.client.post(URL, json={**BODY, "operation": operation})
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 200000
    assert response.json()["data"] == world.rules.result
    command, actor, admin = world.rules.calls[0]
    assert (command.bot_id, command.entity_id, actor, admin) == (BOT, ENTITY, OWNER, False)
    assert (command.operation, command.path) == (operation, BODY["path"])
    assert command.request_id


@pytest.mark.parametrize("body", [
    {}, {**BODY, "operation": "delete"}, {**BODY, "path": ""}, {**BODY, "path": "a" * 4097},
    *[{**BODY, key: "injected"} for key in ("entity_id", "bot_id", "user_id", "is_admin", "stage")],
])
def test_invalid_or_dual_source_bodies_never_call_service(world, body):
    response = world.client.post(URL, json=body)
    assert response.status_code == 422, response.text
    assert not world.rules.calls


def test_admin_collaborator_uses_stable_entity_and_trusted_actor(world):
    world.app.dependency_overrides[require_principal] = lambda: {"user_id": "collaborator"}
    response = world.client.post(URL, params={"user_id": "collaborator", "entity_id": OWNER}, json=BODY)
    assert response.status_code == 200, response.text
    command, actor, admin = world.rules.calls[0]
    assert (command.entity_id, actor, admin) == (ENTITY, "collaborator", False)


def test_member_is_refused_before_rules_service(world):
    world.collaborators.level = PermissionLevel.MEMBER
    world.app.dependency_overrides[require_principal] = lambda: {"user_id": "member"}
    response = world.client.post(URL, params={"user_id": "member", "entity_id": OWNER}, json=BODY)
    assert response.status_code == 404
    assert not world.rules.calls


@pytest.mark.parametrize("principal,options,status", [
    ({}, {}, 401), ({"user_id": OWNER}, {"user_id": "stranger"}, 403),
    (SimpleNamespace(app_id=17, has_user=False), {}, 404),
    ({"user_id": OWNER}, {"entity_id": "absent"}, 404),
    ({"user_id": OWNER}, {"entity_id": OWNER, "owner_id": "conflict"}, 422),
])
def test_principal_grant_and_locator_rejections_do_not_write(world, principal, options, status):
    world.app.dependency_overrides[require_principal] = lambda: principal
    response = world.client.post(URL, params=options, json=BODY)
    assert response.status_code == status, response.text
    assert not world.rules.calls


def test_ambiguous_owner_locator_is_not_arbitrarily_selected(world):
    world.bots.ambiguous = True
    response = world.client.post(URL, json=BODY)
    assert response.status_code == 404
    assert not world.rules.calls


def test_granted_application_still_uses_the_original_admin_checked_service(world):
    world.app.dependency_overrides[require_principal] = lambda: SimpleNamespace(app_id=17, has_user=False)
    world.grants.record = object()
    response = world.client.post(URL, json=BODY)
    assert response.status_code == 200, response.text
    command, actor, admin = world.rules.calls[0]
    assert (command.entity_id, actor, admin) == (ENTITY, OWNER, False)
    assert world.grants.calls == [dict(bot_id=BOT, owner_id=OWNER, user_id=OWNER, app_id=17)]


@pytest.mark.parametrize("code,status", [
    ("permission_denied", 403), ("bot_not_found", 404), ("not_service_bot", 409),
    ("invalid_ignore_path", 409), ("required_build_path:openclaw.json", 409),
    ("ignore_rules_too_large", 409), ("concurrent_update", 409), ("unrecognized", 409),
])
def test_domain_errors_have_safe_public_envelopes(world, code, status):
    world.rules.error = BuildIgnoreError(code)
    response = world.client.post(URL, json=BODY)
    assert response.status_code == status
    assert response.json()["code"] == status * 1000
    assert response.json()["data"] is None
    assert response.json()["message"] == (code if code != "unrecognized" else "build_ignore_unavailable")


def test_boundary_logs_success_and_failures_without_credentials(world, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="start")
    headers = {"Authorization": "Bearer dummy", "Cookie": "IAM_TOKEN=placeholder"}
    response = world.client.post(URL, json=BODY, headers=headers)
    assert response.status_code == 200
    for marker in ("openapi.build_ignore.request", "openapi.build_ignore.response", ENTITY,
                   BODY["path"], "revision", "elapsed_ms", "operator_id"):
        assert marker in caplog.text
    world.rules.error = BuildIgnoreError("invalid_ignore_path")
    response = world.client.post(URL, json={**BODY, "path": "bad\nforged-log"}, headers=headers)
    assert response.status_code == 409
    assert "invalid_ignore_path" in caplog.text
    assert "bad\nforged-log" not in caplog.text
    world.rules.error = RuntimeError("private-driver-error")
    response = world.client.post(URL, json=BODY, headers=headers)
    assert response.status_code == 500
    assert response.json()["message"] == "Build ignore change failed"
    assert "openapi.build_ignore.failure" in caplog.text
    for secret in ("dummy", "placeholder", "private-driver-error"):
        assert secret not in caplog.text and secret not in response.text


def test_public_schema_has_one_strict_write_body_and_no_stage():
    from tests.community.adapters.http.openapi_v1.conftest import public_document

    document = public_document()
    operation = document["paths"]["/openapi/v1/bots/{bot_id}/build-ignore"]["post"]
    parameters = {p["name"] for p in operation["parameters"]}
    assert {"bot_id", "user_id", "entity_id"} <= parameters
    assert "stage" not in parameters
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    model = document["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
    assert set(model["properties"]) == {"operation", "path"}
    assert model["properties"]["operation"]["enum"] == ["add", "remove"]
    assert model["additionalProperties"] is False
