"""Public count requests reuse the existing service behind the real access seam."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from agentclaw.community.api.publish_ignore_service import PublishIgnoreServiceProtocol, PublishIgnoreError

import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector, InstanceProvider, Module

from agentclaw.community.adapters.http.openapi_v1.bots.router_runtime import router
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.api.file_count_service import FileCountServiceProtocol
from agentclaw.community.api.bot_app_grant_service import BotAppGrantServiceProtocol
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from tests.community.adapters.http.openapi_v1.conftest import (
    SeamCollaborators, bind_bot_access_seam, mount_public_error_handlers, user_scoped_client,
)

BOT = "count-bot"
OWNER = "count-owner"
ENTITY = "stable-count-entity"
URL = f"/openapi/v1/bots/{BOT}/file-count"


class Bots:
    row = {"id": 7, "bot_id": BOT, "entity_id": ENTITY, "owner_id": OWNER,
           "env": "test", "bot_type": "service", "active_engine": "openclaw"}

    def list_matches_by_legacy_locator(self, bot_id, locator):
        return [self.row] if bot_id == BOT and locator in {OWNER, ENTITY} else []


class Counts:
    def __init__(self):
        self.calls = []
        self.error = None
        self.result = {"success": True, "scope": "current_instances", "stage": "draft",
                       "path": "workspace/demo", "request_id": "count-request", "timeout_seconds": 2,
                       "results": [{"instance_id": "instance-1", "status": "success", "file_count": 9,
                                    "skills_local_file_count": 2, "complete": True, "timed_out": False}]}

    async def prepare_draft(self, query, actor):
        from agentclaw.community.kernel.file_count import FileCountPolicy
        return FileCountPolicy((), 1, "openclaw")

    async def query(self, query, actor, *, is_admin, policy=None):
        self.calls.append((query, actor, is_admin))
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def world():
    counts = Counts()
    links = AsyncMock()
    collaborators = SeamCollaborators(PermissionLevel.ADMIN)
    grants = SimpleNamespace(record=None, calls=[])

    def find(**key):
        grants.calls.append(key)
        return grants.record if key == dict(bot_id=BOT, owner_id=OWNER, user_id=OWNER, app_id=17) else None

    grants.find = find

    class Bindings(Module):
        def configure(self, binder):
            binder.bind(PublishIgnoreServiceProtocol, to=InstanceProvider(links))
            binder.bind(FileCountServiceProtocol, to=InstanceProvider(counts))
            binder.bind(BotAppGrantServiceProtocol, to=InstanceProvider(grants))
            bind_bot_access_seam(binder, bots=Bots(), collaborators=collaborators)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": OWNER}
    attach_injector(app, Injector([Bindings()]))
    mount_public_error_handlers(app)
    return SimpleNamespace(app=app, client=user_scoped_client(app, OWNER, raise_server_exceptions=False),
                           counts=counts, links=links, collaborators=collaborators, grants=grants)


def test_default_query_uses_the_resolved_entity_not_the_owner(world):
    response = world.client.get(URL, params={"path": "workspace/demo"})
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 200000
    assert response.json()["data"] == world.counts.result
    assert len(world.counts.calls) == 1
    query, actor, admin = world.counts.calls[0]
    assert (query.bot_id, query.entity_id, actor, admin) == (BOT, ENTITY, OWNER, False)
    assert (query.stage, query.count_mode, query.timeout_seconds) == ("draft", "raw", 2)


@pytest.mark.parametrize("count_mode", ["raw", "effective"])
@pytest.mark.parametrize("total,local", [(0, 0), (37, 4)])
def test_scan_partial_counts_remain_successful_and_paired(world, count_mode, total, local):
    world.counts.result["results"][0].update(file_count=total, skills_local_file_count=local,
                                           complete=False, timed_out=True)
    if count_mode == "effective":
        world.counts.result.update(count_mode="effective", ignore_revision=7,
                                   rule_source="build_ignore", exclude_local_skills=False)
    response = world.client.get(URL, params={"path": "workspace/demo", "count_mode": count_mode,
                                            "stage": "online", "timeout_seconds": .2})
    assert response.status_code == 200
    assert response.json()["data"] == world.counts.result
    query, actor, admin = world.counts.calls[0]
    assert (query.stage, query.count_mode, query.timeout_seconds) == ("online", count_mode, .2)
    assert (actor, admin) == (OWNER, False)


def test_mixed_instance_failures_retain_success_rows_and_null_failure_counts(world):
    world.counts.result["success"] = False
    world.counts.result["results"].append({"instance_id": "instance-2", "status": "timeout",
                                          "file_count": None, "skills_local_file_count": None,
                                          "error_code": "timeout"})
    response = world.client.get(URL, params={"path": "workspace/demo"})
    assert response.status_code == 200
    assert response.json()["code"] == 200000
    assert response.json()["data"] == world.counts.result


@pytest.mark.parametrize("options", [
    {}, {"path": ""}, {"path": "x\0x"}, {"path": "a" * 4097},
    {"path": ".", "stage": "release"}, {"path": ".", "count_mode": "other"},
    *[{"path": ".", "timeout_seconds": value} for value in [0, -1, 121, "nan", "inf", "-inf"]],
])
def test_invalid_queries_do_not_call_count_service(world, options):
    response = world.client.get(URL, params=options)
    assert response.status_code == 422, response.text
    assert not world.counts.calls


@pytest.mark.parametrize("budget", [.2, 120])
def test_explicit_budget_boundaries(world, budget):
    response = world.client.get(URL, params={"path": ".", "timeout_seconds": budget})
    assert response.status_code == 200
    assert world.counts.calls[0][0].timeout_seconds == budget


def test_admin_collaborator_uses_owner_locator_but_stable_entity_for_service(world):
    world.app.dependency_overrides[require_principal] = lambda: {"user_id": "collaborator"}
    response = world.client.get(URL, params={"path": ".", "user_id": "collaborator", "entity_id": OWNER})
    assert response.status_code == 200, response.text
    query, actor, admin = world.counts.calls[0]
    assert (query.entity_id, actor, admin) == (ENTITY, "collaborator", False)


def test_member_cannot_count_despite_having_read_access_to_other_runtime_operations(world):
    world.collaborators.level = PermissionLevel.MEMBER
    world.app.dependency_overrides[require_principal] = lambda: {"user_id": "member"}
    response = world.client.get(URL, params={"path": ".", "user_id": "member", "entity_id": OWNER})
    assert response.status_code == 404
    assert not world.counts.calls


@pytest.mark.parametrize("principal,options,status", [
    ({}, {}, 401),
    ({"user_id": OWNER}, {"user_id": "stranger"}, 403),
    (SimpleNamespace(app_id=17, has_user=False), {}, 404),
    ({"user_id": OWNER}, {"entity_id": OWNER, "owner_id": "conflicting-owner"}, 422),
    ({"user_id": OWNER}, {"entity_id": "absent-entity"}, 404),
])
def test_principal_grant_and_locator_rejections_never_call_service(world, principal, options, status):
    world.app.dependency_overrides[require_principal] = lambda: principal
    response = world.client.get(URL, params={"path": ".", **options})
    assert response.status_code == status, response.text
    assert not world.counts.calls


def test_retiring_owner_alias_still_resolves_same_entity(world):
    response = world.client.get(URL, params={"path": ".", "owner_id": OWNER})
    assert response.status_code == 200
    assert world.counts.calls[0][0].entity_id == ENTITY


@pytest.mark.parametrize("code,status", [
    ("permission_denied", 403), ("bot_not_found", 404), ("not_service_bot", 409),
    ("stage_not_bound", 409), ("binding_conflict", 409), ("unsupported_provider", 501),
    ("no_current_instances", 409), ("invalid_device_snapshot", 409), ("unrecognized", 409),
])
def test_service_domain_errors_use_local_public_error_envelopes(world, code, status):
    from agentclaw.community.kernel.file_count import FileCountError

    world.counts.error = FileCountError(code)
    response = world.client.get(URL, params={"path": "."})
    assert response.status_code == status
    assert response.json()["code"] == status * 1000
    assert response.json()["data"] is None
    assert response.json()["message"] == (code if code != "unrecognized" else "file_count_unavailable")


def test_boundary_logs_request_response_and_failure_without_credentials(world, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="start")
    auth_marker, cookie_marker = "dummy", "placeholder"
    headers = {"Authorization": f"Bearer {auth_marker}", "Cookie": f"IAM_TOKEN={cookie_marker}"}
    response = world.client.get(URL, params={"path": "workspace/demo"}, headers=headers)
    assert response.status_code == 200
    assert "openapi.file_count.request" in caplog.text
    assert "openapi.file_count.response" in caplog.text
    assert "skills_local_file_count" in caplog.text and "stable-count-entity" in caplog.text
    assert "timeout_seconds" in caplog.text and "elapsed_ms" in caplog.text
    world.counts.error = RuntimeError("qa-private-exception")
    response = world.client.get(URL, params={"path": "."}, headers=headers)
    assert response.status_code == 500
    assert response.json()["message"] == "File count failed"
    assert "openapi.file_count.failure" in caplog.text and "RuntimeError" in caplog.text
    for secret in [auth_marker, cookie_marker, "qa-private-exception"]:
        assert secret not in caplog.text and secret not in response.text


def test_registered_public_schema_exposes_budget_mode_and_default_stage():
    from tests.community.adapters.http.openapi_v1.conftest import public_document

    operation = public_document()["paths"]["/openapi/v1/bots/{bot_id}/file-count"]["get"]
    parameters = {p["name"]: p for p in operation["parameters"]}
    assert parameters["path"]["required"] is True
    assert parameters["stage"]["schema"]["default"] == "draft"
    assert parameters["count_mode"]["schema"]["default"] == "raw"
    assert parameters["timeout_seconds"]["schema"]["default"] == 2
    assert "user_id" in parameters and "entity_id" in parameters


def test_application_needs_addressed_bot_grant_and_retains_admin_service_check(world):
    world.app.dependency_overrides[require_principal] = lambda: SimpleNamespace(app_id=17, has_user=False)
    world.grants.record = object()
    response = world.client.get(URL, params={"path": "."})
    assert response.status_code == 200, response.text
    assert world.grants.calls == [dict(bot_id=BOT, owner_id=OWNER, user_id=OWNER, app_id=17)]
    query, actor, admin = world.counts.calls[0]
    assert (query.entity_id, actor, admin) == (ENTITY, OWNER, False)
    world.counts.calls.clear()
    denied = world.client.get(URL, params={"path": ".", "entity_id": "other-owner"})
    assert denied.status_code == 404
    assert not world.counts.calls


PRECHECK = f"/openapi/v1/bots/{BOT}/publish/precheck"
DEPLOY = {"stage": "verify"}


def test_precheck_resolves_stable_entity_and_service_denial(world):
    world.counts.result["ignore_revision"] = 1
    world.links.draft_symlinks.return_value = {"results": [{"status": "success", "conflicts": []}]}
    response = world.client.post(PRECHECK, json=DEPLOY)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == response.json()["data"]["decision"] == "PASS"
    assert world.counts.calls[0][0].entity_id == ENTITY
    args = world.links.draft_symlinks.await_args
    assert (args.args[0].entity_id, args.args[0].stage, args.args[1].engine, args.args[2]) == (ENTITY, "verify", "openclaw", OWNER)
    assert args.kwargs == {"progress": []}
    world.links.draft_symlinks.side_effect = PublishIgnoreError("permission_denied")
    assert world.client.post(PRECHECK, json=DEPLOY).status_code == 403


def test_member_cannot_precheck(world):
    world.collaborators.level = PermissionLevel.MEMBER
    world.app.dependency_overrides[require_principal] = lambda: {"user_id": "member"}
    response = world.client.post(PRECHECK, params={"user_id": "member", "entity_id": OWNER}, json=DEPLOY)
    assert response.status_code == 404
    assert not world.counts.calls and not world.links.draft_symlinks.called


@pytest.mark.parametrize("bad", [{"version": None}, {"stage": "draft"}, {"version": 0},
                                 {"version": True}, {"phase": "BEFORE_BUILD"}, {"target_id": "manual"}])
def test_precheck_invalid_request_never_scans(world, bad):
    assert world.client.post(PRECHECK, json={**DEPLOY, **bad}).status_code == 422
    assert not world.counts.calls and not world.links.draft_symlinks.called
