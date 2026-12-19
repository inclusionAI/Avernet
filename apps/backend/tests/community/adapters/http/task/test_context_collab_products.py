"""Product routes retain DI, endpoint-specific trusted actor scopes and guards."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.community.framework.coverage_gate import _walk_apiroutes
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.adapters.http.task.product_body_limits import (
    MAX_PRODUCT_BODY_BYTES,
    ProductBodyLimitRoute,
)
from agentclaw.community.adapters.http.task.context_collab.events import report_progress
from agentclaw.community.adapters.http.task.context_collab.products import (
    internal_rollout_reader,
)
from agentclaw.community.adapters.http.task.product_profiles import (
    create_collet,
    create_profile,
    interactive,
    query_rollouts,
    stage_messages,
    update_profile,
)
from agentclaw.community.api.task.collaboration_template_admin import (
    CollaborationTemplateAdminProtocol,
)
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError, Forbidden
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError,
    ContextCollabValidationError,
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.collet import (
    Collet,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfile,
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.profile_record import (
    ProductProfileRecord,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
    RolloutList,
    StageRolloutDetails,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    default_composition,
)

BASE = "/api/v1/collaboration/task/context_collab"
LEGACY = "/api/v1/collaboration/task/products"
STAGES = """stages:
  - name: build
    candidates: [{type: bot, uuid: worker}]
    depends_on: []
    acceptance: {condition: tests pass}
"""


@pytest.fixture
def delivery():
    service = AsyncMock(spec=ProductProfileServiceProtocol)
    template_service = AsyncMock(spec=CollaborationTemplateAdminProtocol)
    template_service.update_record.return_value = agentclaw_template_update_result()
    template_service.create_record.return_value = agentclaw_template_create_result()
    actors = []

    async def profile(name, stages, **kwargs):
        actors.append(current_actor_context())
        return ProductProfile(7, name, default_composition(), stages)

    async def collet(profile_id, content, **kwargs):
        actors.append(current_actor_context())
        return Collet(11, profile_id, content, StatusEnum.CREATE)

    async def update(
        profile_id, *, name=None, description=None, stages=None, status=None
    ):
        actors.append(current_actor_context())
        return ProductProfileRecord(
            ProductProfile(
                profile_id,
                name or "updated",
                default_composition(),
                stages or STAGES,
            ),
            description or "",
            status or ProductProfileStatus.DRAFT,
            "human:authenticated-staff",
            "human:authenticated-staff",
        )

    async def messages(stage_rollout_id, *, limit=50):
        actors.append(current_actor_context())
        return StageRolloutDetails(
            stage_rollout_id,
            "persisted-session",
            [{"role": "assistant", "content": "artifact ready"}],
            True,
            limit,
        )

    service.query_stage_rollout_details.side_effect = messages
    service.create_product_profile.side_effect = profile
    service.create_product_collet.side_effect = collet
    service.update_product_profile.side_effect = update

    async def rollouts(collet_id, all_rollout=True):
        actors.append(current_actor_context())
        return RolloutList(
            [
                ColletRollout(
                    collet_id, 5, [], "implement the feature", StatusEnum.CREATE
                )
            ],
            31,
            5,
            False,
        )

    async def intervene(collet_rollout_id, interactive_uuid, interactive_context):
        actors.append(current_actor_context())
        return InteractiveResult(AdjustTypeEnum.RE_DO, "feedback accepted")

    service.query_collet_rollout.side_effect = rollouts
    service.interactive.side_effect = intervene
    injector = Injector(auto_bind=False)
    injector.binder.bind(ProductProfileServiceProtocol, to=service)
    injector.binder.bind(CollaborationTemplateAdminProtocol, to=template_service)
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    mount_collaboration_routers(app)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        "provider-id", "authenticated-staff", "test"
    )
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            service=service,
            template_service=template_service,
            actors=actors,
        )


@pytest.mark.parametrize("path", [BASE + "/product_profiles", LEGACY + "/profiles"])
def test_create_profile_delegates_to_service(delivery, path):
    response = delivery.client.post(path, json={"name": "coding", "stages": STAGES})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["id"], data["name"], data["stages"]) == (7, "coding", STAGES)
    assert data["composition"]["relations"][0] == {
        "type": "MethodRelationTemplate",
        "source_method": "MultiRollout",
        "target_method": "Swarm",
        "relation": "nest",
    }
    delivery.service.create_product_profile.assert_awaited_once_with("coding", STAGES)
    delivery.service.create_product_collet.assert_not_awaited()
    assert delivery.actors == [
        ActorContext(PrincipalRef("human", "authenticated-staff"), "api")
    ]


@pytest.mark.parametrize("path", [BASE + "/product_profiles", LEGACY + "/profiles"])
def test_create_profile_translates_standard_collaboration_mode(delivery, path):
    response = delivery.client.post(
        path,
        json={
            "name": "coding",
            "stages": STAGES,
            "collaboration": {
                "mode": "CollabModeReact",
                "parameters": {"max_rollout_num": 2},
                "product_key": "todo",
                "bindings": {},
            },
        },
    )
    assert response.status_code == 200, response.text
    expected = CollaborationOptions(
        {
            "kind": "standard_mode",
            "mode": "CollabModeReact",
            "parameters": {"max_rollout_num": 2},
        },
        "todo",
        {},
    )
    delivery.service.create_product_profile.assert_awaited_once_with(
        "coding", STAGES, collaboration=expected
    )


@pytest.mark.parametrize(
    "collaboration",
    [
        {
            "kind": "template",
            "template_id": "relay_central",
            "template_version": "2",
            "parameters": {},
        },
        {"mode": "CollabModeReact", "dsl": 'single(candidates=["bot-a"])'},
    ],
)
@pytest.mark.parametrize("path", [BASE + "/product_profiles", LEGACY + "/profiles"])
def test_create_profile_rejects_old_or_ambiguous_collaboration(
    delivery, path, collaboration
):
    response = delivery.client.post(
        path,
        json={
            "name": "coding",
            "stages": STAGES,
            "collaboration": collaboration,
        },
    )
    assert response.status_code == 422, response.text
    delivery.service.create_product_profile.assert_not_awaited()


def agentclaw_template_create_result():
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
        CollaborationTemplateCreateResult,
    )

    return CollaborationTemplateCreateResult(9, 1, "digest-create", True)


def agentclaw_template_update_result():
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
        CollaborationTemplateUpdateResult,
    )

    return CollaborationTemplateUpdateResult(3, 2, "digest-2")


def test_creation_entry_logs_route_and_size_without_payload(delivery, caplog):
    stage_marker = "private-stage-marker"
    content_marker = "private-content-marker"
    logger_name = "start"

    with caplog.at_level(logging.INFO, logger=logger_name):
        delivery.client.post(
            BASE + "/product_profiles",
            json={
                "name": "coding",
                "stages": STAGES.replace("tests pass", stage_marker),
            },
        )
        profile_entry = next(
            record.getMessage()
            for record in caplog.records
            if "product_profile.http.create.start" in record.getMessage()
        )
        assert stage_marker not in caplog.text
        assert "stage_bytes=" in profile_entry

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=logger_name):
        delivery.client.post(
            BASE + "/collets",
            json={"profile_id": 7, "content": content_marker},
        )
        collet_entry = next(
            record.getMessage()
            for record in caplog.records
            if "product_collet.http.create.start" in record.getMessage()
        )
        assert content_marker not in caplog.text
        assert "profile_id=7" in collet_entry
        assert "content_bytes=" in collet_entry


def test_update_profile_delegates_to_service_and_returns_metadata(delivery):
    body = {
        "name": "coding-v2",
        "description": "ready",
        "status": "ONLINE",
    }
    response = delivery.client.patch(LEGACY + "/profiles/7", json=body)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["id"] == 7
    assert data["name"] == "coding-v2"
    assert data["description"] == "ready"
    assert data["status"] == "ONLINE"
    assert data["creator"] == data["modifer"] == "human:authenticated-staff"
    delivery.service.update_product_profile.assert_awaited_once_with(
        7,
        name="coding-v2",
        description="ready",
        stages=None,
        status=ProductProfileStatus.ONLINE,
    )
    assert delivery.actors[-1] == ActorContext(
        PrincipalRef("human", "authenticated-staff"), "api"
    )


def test_update_profile_logs_entry_without_payload(delivery, caplog):
    stage_marker = "private-update-stage-marker"
    with caplog.at_level(logging.INFO, logger="start"):
        delivery.client.patch(
            LEGACY + "/profiles/7",
            json={
                "stages": STAGES.replace("tests pass", stage_marker),
                "status": "OFFLINE",
            },
        )
    entry = next(
        record.getMessage()
        for record in caplog.records
        if "product_profile.http.update.start" in record.getMessage()
    )
    assert stage_marker not in caplog.text
    assert "profile_id=7" in entry
    assert "fields=['stages', 'status']" in entry
    assert "stage_bytes=" in entry


def test_update_profile_requires_at_least_one_strict_field(delivery):
    assert delivery.client.patch(LEGACY + "/profiles/7", json={}).status_code == 422
    assert (
        delivery.client.patch(
            LEGACY + "/profiles/7", json={"name": None, "description": None}
        ).status_code
        == 422
    )
    assert (
        delivery.client.patch(
            LEGACY + "/profiles/7", json={"status": "DRAFT"}
        ).status_code
        == 422
    )
    assert (
        delivery.client.patch(
            LEGACY + "/profiles/7",
            json={"name": "coding", "stages": {"stages": []}, "context": {}},
        ).status_code
        == 422
    )
    delivery.service.update_product_profile.assert_not_awaited()


@pytest.mark.parametrize(
    "path,expected_actor",
    [
        (
            BASE + "/collets",
            ActorContext(PrincipalRef("human", "authenticated-staff"), "api"),
        ),
        (
            LEGACY + "/collets",
            ActorContext(
                PrincipalRef("system", "product-runtime-ingress"), "product_create"
            ),
        ),
    ],
)
def test_create_collet_delegates_with_route_specific_actor(
    delivery, path, expected_actor
):
    ambient = ActorContext(PrincipalRef("human", "not-the-http-caller"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.post(
            path, json={"profile_id": 7, "content": "implement the feature"}
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {
        "id": 11,
        "profile_id": 7,
        "content": "implement the feature",
        "status": "CREATE",
    }
    delivery.service.create_product_collet.assert_awaited_once_with(
        7, "implement the feature"
    )
    delivery.service.create_product_profile.assert_not_awaited()
    assert delivery.actors == [expected_actor]


def test_create_collet_accepts_explicit_candidate_scope(delivery):
    response = delivery.client.post(
        BASE + "/collets",
        json={
            "profile_id": 7,
            "content": "implement the feature",
            "candidate_scope": {
                "kind": "allowlist",
                "bot_ids": ["bot-a", "bot-b"],
            },
        },
    )
    assert response.status_code == 200, response.text
    delivery.service.create_product_collet.assert_awaited_once_with(
        7,
        "implement the feature",
        candidate_scope=CandidateScope("allowlist", ("bot-a", "bot-b")),
    )


def test_trusted_collet_create_maps_initiator_bot_to_candidate_scope_binding(delivery):
    response = delivery.client.post(
        LEGACY + "/collets",
        json={
            "profile_id": 7,
            "content": "implement the feature",
            "initiator_bot_uuid": "bot-a:entity-a",
        },
    )
    assert response.status_code == 200, response.text
    delivery.service.create_product_collet.assert_awaited_once_with(
        7,
        "implement the feature",
        candidate_scope_binding=CandidateScopeBinding(
            INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
            "bot-a:entity-a",
        ),
    )


def test_create_collet_rejects_initiator_bot_on_authenticated_route(delivery):
    response = delivery.client.post(
        BASE + "/collets",
        json={
            "profile_id": 7,
            "content": "implement the feature",
            "initiator_bot_uuid": "bot-a:entity-a",
        },
    )
    assert response.status_code == 422, response.text
    assert response.json()["message"] == "Invalid context collab request"
    delivery.service.create_product_collet.assert_not_awaited()


def test_create_collet_rejects_malformed_or_conflicting_initiator_bot(delivery):
    for body in (
        {"initiator_bot_uuid": "bot-without-entity"},
        {
            "initiator_bot_uuid": "bot-a:entity-a",
            "candidate_scope": {"kind": "allowlist", "bot_ids": ["bot-b:entity-b"]},
        },
    ):
        response = delivery.client.post(
            LEGACY + "/collets", json={**body, "profile_id": 7, "content": "request"}
        )
        assert response.status_code == 422, response.text
    delivery.service.create_product_collet.assert_not_awaited()


def test_create_collet_rejects_public_candidate_scope(delivery):
    assert (
        delivery.client.post(
            BASE + "/collets",
            json={
                "profile_id": 7,
                "content": "request",
                "candidate_scope": {"kind": "public", "bot_ids": []},
            },
        ).status_code
        == 422
    )
    delivery.service.create_product_collet.assert_not_awaited()


@pytest.mark.parametrize("auth_status", [302, 401])
@pytest.mark.parametrize("supplied_cookie", [False, True])
def test_legacy_collet_create_never_resolves_a_login(
    delivery, auth_status, supplied_cookie
):
    auth_calls = []

    def require_login():
        auth_calls.append(True)
        raise HTTPException(auth_status, "login required")

    delivery.client.app.dependency_overrides[get_current_user] = require_login
    ambient = ActorContext(PrincipalRef("human", "untrusted-ambient"), "test")
    headers = {"X-User-Id": "spoofed", "X-Avernet-Principal": "spoofed"}
    if supplied_cookie:
        headers["Cookie"] = "session=untrusted"
    with actor_context_scope(ambient):
        response = delivery.client.post(
            LEGACY + "/collets",
            json={"profile_id": 7, "content": "implement the feature"},
            headers=headers,
            follow_redirects=False,
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert auth_calls == []
    assert delivery.actors == [
        ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_create"
        )
    ]
    delivery.service.create_product_collet.assert_awaited_once_with(
        7, "implement the feature"
    )


@pytest.mark.parametrize(
    "path,body",
    [
        ("/product_profiles", {"name": "coding", "stages": STAGES}),
        ("/collets", {"profile_id": 7, "content": "request"}),
    ],
)
def test_creation_requires_http_auth_even_with_ambient_actor(delivery, path, body):
    def unauthenticated():
        raise HTTPException(401, "not authenticated")

    delivery.client.app.dependency_overrides[get_current_user] = unauthenticated
    with actor_context_scope(ActorContext(PrincipalRef("human", "ambient"), "test")):
        assert delivery.client.post(BASE + path, json=body).status_code == 401
    delivery.service.create_product_profile.assert_not_awaited()
    delivery.service.create_product_collet.assert_not_awaited()


@pytest.mark.parametrize(
    "path,body",
    [
        ("/product_profiles", {"stages": STAGES}),
        ("/product_profiles", {"name": "coding"}),
        ("/product_profiles", {"name": "", "stages": STAGES}),
        ("/product_profiles", {"name": "coding", "stages": {"stages": []}}),
        ("/product_profiles", {"name": "coding", "stages": STAGES, "composition": {}}),
        ("/product_profiles", {"name": "coding", "stages": STAGES, "creator": "spoof"}),
        ("/collets", {"profile_id": True, "content": "request"}),
        ("/collets", {"profile_id": "7", "content": "request"}),
        ("/collets", {"profile_id": 0, "content": "request"}),
        ("/collets", {"profile_id": 7, "content": ""}),
        ("/collets", {"content": "request"}),
        ("/collets", {"profile_id": 7, "content": "request", "context": {}}),
        ("/collets", {"profile_id": 7, "content": "request", "request_id": "removed"}),
    ],
)
def test_invalid_bodies_do_not_call_service(delivery, path, body):
    assert delivery.client.post(BASE + path, json=body).status_code == 422
    delivery.service.create_product_profile.assert_not_awaited()
    delivery.service.create_product_collet.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status",
    [
        (ContextCollabNotFoundError("profile missing"), 404),
        (ContextCollabValidationError("invalid workflow"), 422),
        (ContextCollabVersionConflict("conflict"), 409),
        (Forbidden("not authorized"), 403),
    ],
)
@pytest.mark.parametrize("kind", ["product_profiles", "collets"])
def test_service_failures_are_not_reported_as_success(delivery, kind, error, status):
    if kind == "product_profiles":
        method = delivery.service.create_product_profile
        body = {"name": "coding", "stages": STAGES}
    else:
        method = delivery.service.create_product_collet
        body = {"profile_id": 7, "content": "request"}
    method.side_effect = error
    response = delivery.client.post(f"{BASE}/{kind}", json=body)
    assert response.status_code == status, response.text
    if isinstance(error, Forbidden):
        assert response.json() == {"detail": "not authorized"}
    elif isinstance(error, ContextCollabVersionConflict):
        # The 409 envelope deliberately carries the closed-set reason
        # discriminant (errors.py / errors_payloads.py) executors branch on.
        assert response.json()["data"] == {"reason": "revision_conflict"}
    else:
        assert response.json()["data"] is None
    method.assert_awaited_once()


@pytest.mark.parametrize("kind", ["product_profiles", "collets"])
def test_request_is_bounded_before_json_parsing(delivery, kind):
    response = delivery.client.post(
        f"{BASE}/{kind}",
        content=b"x" * (MAX_PRODUCT_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    delivery.service.create_product_profile.assert_not_awaited()
    delivery.service.create_product_collet.assert_not_awaited()


def test_registration_shares_guarded_handlers_and_keeps_existing_routes(delivery):
    app = delivery.client.app
    for path, handler in [
        (BASE + "/product_profiles", create_profile),
        (LEGACY + "/profiles/{profile_id}", update_profile),
        (BASE + "/collets", create_collet),
        (BASE + "/events", report_progress),
        (BASE + "/stages/{stage_rollout_id}/messages", stage_messages),
        (LEGACY + "/stages/{stage_rollout_id}/messages", stage_messages),
        (BASE + "/collets/{collet_id}/rollouts", query_rollouts),
        (LEGACY + "/collets/{collet_id}/rollouts", query_rollouts),
        (BASE + "/rollouts/{rollout_id}/interactive", interactive),
        (LEGACY + "/rollouts/{rollout_id}/interactive", interactive),
    ]:
        routes = [
            r for full_path, r in _walk_apiroutes(app.routes) if full_path == path
        ]
        assert len(routes) == 1
        assert routes[0].endpoint is handler
        assert isinstance(routes[0], ProductBodyLimitRoute)
    paths = app.openapi()["paths"]
    assert "post" in paths[BASE]
    assert "x-avernet-security" not in paths[BASE + "/events"]["post"]
    assert "/api/v1/collaboration/task/product-progress" not in paths
    assert (
        delivery.client.post(
            "/api/v1/collaboration/task/product-progress", json={}
        ).status_code
        == 404
    )
    assert "get" in paths[BASE + "/{collab_context_id}"]
    assert "post" in paths[BASE + "/{collab_context_id}/events"]
    assert "post" in paths[LEGACY + "/profiles"]
    assert "patch" in paths[LEGACY + "/profiles/{profile_id}"]
    assert "post" in paths[LEGACY + "/collets"]
    assert "get" in paths[BASE + "/collets/{collet_id}/rollouts"]
    assert "get" in paths[LEGACY + "/collets/{collet_id}/rollouts"]
    assert "post" in paths[BASE + "/rollouts/{rollout_id}/interactive"]
    assert "post" in paths[LEGACY + "/rollouts/{rollout_id}/interactive"]
    schemas = app.openapi()["components"]["schemas"]
    assert schemas["ProfileCreate"]["required"] == ["name", "stages"]
    assert schemas["ColletCreate"]["required"] == ["content"]
    assert {"type": "null"} in schemas["ColletCreate"]["properties"]["profile_id"][
        "anyOf"
    ]
    assert schemas["ProfileCreate"]["additionalProperties"] is False
    assert schemas["ColletCreate"]["additionalProperties"] is False
    assert "required" not in schemas["ProfileUpdate"]
    assert schemas["ProfileUpdate"]["additionalProperties"] is False


@pytest.mark.parametrize("base", [BASE, LEGACY])
@pytest.mark.parametrize("limit", [None, 1, 101, 200])
def test_stage_details_delegate_with_route_specific_actor(delivery, base, limit):
    ambient = ActorContext(PrincipalRef("human", "not-the-http-caller"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.get(
            base + "/stages/23/messages",
            params={} if limit is None else {"limit": limit},
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {
        "stage_rollout_id": 23,
        "session_id": "persisted-session",
        "messages": [{"role": "assistant", "content": "artifact ready"}],
        "bound": True,
        "limit": 50 if limit is None else limit,
        "order": "provider-defined",
        "complete": None,
    }
    delivery.service.query_stage_rollout_details.assert_awaited_once_with(
        23, limit=50 if limit is None else limit
    )
    expected = (
        ActorContext(PrincipalRef("human", "authenticated-staff"), "api")
        if base == BASE
        else ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_query"
        )
    )
    assert len(delivery.actors) == 1
    assert delivery.actors[0] == expected
    delivery.service.create_product_collet.assert_not_awaited()


def test_unbound_stage_details_do_not_fabricate_a_session(delivery):
    method = delivery.service.query_stage_rollout_details
    method.side_effect = None
    method.return_value = StageRolloutDetails(23, "", [], False, 50)
    response = delivery.client.get(BASE + "/stages/23/messages")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["bound"] is False
    assert response.json()["data"]["session_id"] == ""
    assert response.json()["data"]["messages"] == []
    method.assert_awaited_once_with(23, limit=50)


@pytest.mark.parametrize("limit", ["0", "201", "-1", "abc", "1.5"])
def test_stage_details_reject_invalid_limits_before_service_call(delivery, limit):
    response = delivery.client.get(
        BASE + "/stages/23/messages", params={"limit": limit}
    )
    assert response.status_code == 422
    delivery.service.query_stage_rollout_details.assert_not_awaited()


def test_stage_details_reject_noninteger_identity_before_service_call(delivery):
    response = delivery.client.get(BASE + "/stages/not-an-id/messages")
    assert response.status_code == 422
    delivery.service.query_stage_rollout_details.assert_not_awaited()


def test_stage_details_require_http_auth_even_with_ambient_actor(delivery):
    def unauthenticated():
        raise HTTPException(401, "not authenticated")

    delivery.client.app.dependency_overrides[get_current_user] = unauthenticated
    ambient = ActorContext(PrincipalRef("human", "ambient"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.get(BASE + "/stages/23/messages")
        assert current_actor_context() == ambient
    assert response.status_code == 401
    delivery.service.query_stage_rollout_details.assert_not_awaited()


@pytest.mark.parametrize(
    "error,status",
    [
        (ContextCollabNotFoundError("stage missing"), 404),
        (ContextCollabValidationError("untrustworthy route"), 422),
        (Forbidden("not authorized"), 403),
    ],
)
def test_stage_details_map_domain_failures_and_restore_actor(delivery, error, status):
    delivery.service.query_stage_rollout_details.side_effect = error
    ambient = ActorContext(PrincipalRef("human", "ambient"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.get(BASE + "/stages/23/messages")
        assert current_actor_context() == ambient
    assert response.status_code == status, response.text
    assert response.json().get("data") is None
    delivery.service.query_stage_rollout_details.assert_awaited_once_with(23, limit=50)


def test_stage_details_do_not_hide_provider_failures(delivery):
    delivery.service.query_stage_rollout_details.side_effect = RuntimeError(
        "message provider unavailable"
    )
    with pytest.raises(RuntimeError, match="message provider unavailable"):
        delivery.client.get(BASE + "/stages/23/messages")


def test_stage_details_openapi_declares_get_and_bounded_limit(delivery):
    operation = delivery.client.app.openapi()["paths"][
        BASE + "/stages/{stage_rollout_id}/messages"
    ]["get"]
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
    assert parameters["stage_rollout_id"]["required"] is True
    assert parameters["stage_rollout_id"]["in"] == "path"
    assert parameters["limit"]["schema"]["default"] == 50
    assert parameters["limit"]["schema"]["minimum"] == 1
    assert parameters["limit"]["schema"]["maximum"] == 200


@pytest.mark.parametrize("base", [BASE, LEGACY])
def test_rollout_query_delegates_with_route_specific_actor(delivery, base):
    ambient = ActorContext(PrincipalRef("human", "not-the-http-caller"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.get(base + "/collets/23/rollouts")
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["revision"] == 31
    assert data["current_rollout_id"] == 5
    assert data["stopped"] is False
    assert "multi_rollout_control" not in data
    assert data["rollouts"][0]["collet_id"] == 23
    assert data["rollouts"][0]["rollout_id"] == 5
    delivery.service.query_collet_rollout.assert_awaited_once_with(23, True)
    expected = ActorContext(
        PrincipalRef("system", "product-runtime-ingress"), "product_query"
    )
    assert delivery.actors == [expected]


@pytest.mark.parametrize("all_rollout", [True, False])
def test_rollout_query_forwards_the_view_flag(delivery, all_rollout):
    response = delivery.client.get(
        BASE + "/collets/23/rollouts", params={"all_rollout": all_rollout}
    )
    assert response.status_code == 200, response.text
    delivery.service.query_collet_rollout.assert_awaited_once_with(23, all_rollout)


@pytest.mark.parametrize(
    ("path", "expected_actor"),
    [
        (
            BASE,
            ActorContext(PrincipalRef("human", "authenticated-staff"), "api"),
        ),
        (
            LEGACY,
            ActorContext(
                PrincipalRef("human", "product-runtime-ingress"), "product_interactive"
            ),
        ),
    ],
)
def test_interactive_delegates_with_route_specific_actor(
    delivery, path, expected_actor
):
    ambient = ActorContext(PrincipalRef("human", "not-the-http-caller"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.post(
            path + "/rollouts/9/interactive",
            json={"interactive_uuid": "uuid-1", "interactive_context": "redo it"},
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"type": "RE_DO", "message": "feedback accepted"}
    delivery.service.interactive.assert_awaited_once_with(9, "uuid-1", "redo it")
    assert delivery.actors == [expected_actor]


@pytest.mark.parametrize("auth_status", [302, 401])
@pytest.mark.parametrize("supplied_cookie", [False, True])
def test_original_product_interactive_never_resolves_a_login(
    delivery, auth_status, supplied_cookie
):
    auth_calls = []

    def require_login():
        auth_calls.append(True)
        raise HTTPException(auth_status, "login required")

    delivery.client.app.dependency_overrides[get_current_user] = require_login
    ambient = ActorContext(PrincipalRef("human", "untrusted-ambient"), "test")
    headers = {"X-User-Id": "spoofed", "X-Avernet-Principal": "spoofed"}
    if supplied_cookie:
        headers["Cookie"] = "session=untrusted"
    with actor_context_scope(ambient):
        response = delivery.client.post(
            LEGACY + "/rollouts/9/interactive",
            json={"interactive_uuid": "uuid-1", "interactive_context": "redo it"},
            headers=headers,
            follow_redirects=False,
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert auth_calls == []
    assert delivery.actors == [
        ActorContext(
            PrincipalRef("human", "product-runtime-ingress"), "product_interactive"
        )
    ]
    delivery.service.interactive.assert_awaited_once_with(9, "uuid-1", "redo it")


def test_interactive_rejects_unknown_fields_before_service(delivery):
    response = delivery.client.post(
        BASE + "/rollouts/9/interactive",
        json={
            "interactive_uuid": "uuid-1",
            "interactive_context": "redo it",
            "actor": "spoofed",
        },
    )
    assert response.status_code == 422
    delivery.service.interactive.assert_not_awaited()


@pytest.mark.parametrize("auth_status", [302, 401])
@pytest.mark.parametrize("supplied_cookie", [False, True])
def test_internal_rollout_query_never_resolves_a_login(
    delivery, auth_status, supplied_cookie
):
    auth_calls = []

    def require_login():
        auth_calls.append(True)
        raise HTTPException(auth_status, "login required")

    delivery.client.app.dependency_overrides[get_current_user] = require_login
    ambient = ActorContext(PrincipalRef("human", "untrusted-ambient"), "test")
    headers = {"X-User-Id": "spoofed", "X-Avernet-Principal": "spoofed"}
    if supplied_cookie:
        headers["Cookie"] = "session=untrusted"
    with actor_context_scope(ambient):
        response = delivery.client.get(
            BASE + "/collets/23/rollouts",
            params={"all_rollout": "false", "actor": "spoofed"},
            headers=headers,
            follow_redirects=False,
        )
        assert current_actor_context() == ambient
    assert response.status_code == 200, response.text
    assert auth_calls == []
    assert delivery.actors == [
        ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_query")
    ]
    delivery.service.query_collet_rollout.assert_awaited_once_with(23, False)


@pytest.mark.parametrize("auth_status", [302, 401])
@pytest.mark.parametrize(
    "method,path,body",
    [
        ("post", BASE + "/product_profiles", {"name": "coding", "stages": STAGES}),
        ("post", BASE + "/collets", {"profile_id": 7, "content": "implement"}),
        (
            "post",
            BASE + "/rollouts/9/interactive",
            {"interactive_uuid": "uuid-1", "interactive_context": "redo it"},
        ),
    ],
)
def test_other_product_routes_still_require_login(
    delivery, auth_status, method, path, body
):
    def require_login():
        raise HTTPException(auth_status, "login required")

    delivery.client.app.dependency_overrides[get_current_user] = require_login
    ambient = ActorContext(PrincipalRef("human", "ambient"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.request(
            method, path, json=body, follow_redirects=False
        )
        assert current_actor_context() == ambient
    assert response.status_code == auth_status, response.text
    assert delivery.actors == []
    assert delivery.service.mock_calls == []


@pytest.mark.parametrize(
    "error,status",
    [
        (ContextCollabNotFoundError("collet missing"), 404),
        (ContextCollabValidationError("invalid query"), 422),
        (Forbidden("not authorized"), 403),
    ],
)
def test_internal_rollout_query_preserves_errors_and_actor_scope(
    delivery, error, status
):
    async def fail(*args):
        delivery.actors.append(current_actor_context())
        raise error

    delivery.service.query_collet_rollout.side_effect = fail
    ambient = ActorContext(PrincipalRef("human", "ambient"), "test")
    with actor_context_scope(ambient):
        response = delivery.client.get(BASE + "/collets/23/rollouts")
        assert current_actor_context() == ambient
    assert response.status_code == status, response.text
    assert response.json().get("data") is None
    assert delivery.actors == [
        ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_query")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_internal_reader_restores_actor_in_the_same_task(failed):
    ambient = ActorContext(PrincipalRef("human", "ambient"), "test")
    with actor_context_scope(ambient):
        scope = internal_rollout_reader()
        await anext(scope)
        assert current_actor_context() == ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_query"
        )
        if failed:
            with pytest.raises(RuntimeError, match="query failed"):
                await scope.athrow(RuntimeError("query failed"))
        else:
            with pytest.raises(StopAsyncIteration):
                await anext(scope)
        assert current_actor_context() == ambient


@pytest.mark.parametrize("auth_status", [302, 401])
@pytest.mark.parametrize("supplied_cookie", [False, True])
def test_original_product_read_routes_never_resolve_a_login(
    delivery, auth_status, supplied_cookie
):
    auth_calls = []

    def require_login():
        auth_calls.append(True)
        raise HTTPException(auth_status, "login required")

    delivery.client.app.dependency_overrides[get_current_user] = require_login
    ambient = ActorContext(PrincipalRef("human", "untrusted-ambient"), "test")
    headers = {"X-User-Id": "spoofed", "X-Avernet-Principal": "spoofed"}
    if supplied_cookie:
        headers["Cookie"] = "session=untrusted"
    with actor_context_scope(ambient):
        rollout_response = delivery.client.get(
            LEGACY + "/collets/23/rollouts", headers=headers, follow_redirects=False
        )
        assert current_actor_context() == ambient
        stage_response = delivery.client.get(
            LEGACY + "/stages/23/messages", headers=headers, follow_redirects=False
        )
        assert current_actor_context() == ambient
    assert rollout_response.status_code == 200, rollout_response.text
    assert stage_response.status_code == 200, stage_response.text
    assert auth_calls == []
    assert delivery.actors == [
        ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_query"
        ),
        ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_query"
        ),
    ]
    delivery.service.query_collet_rollout.assert_awaited_once_with(23, True)
    delivery.service.query_stage_rollout_details.assert_awaited_once_with(23, limit=50)


def test_collaboration_template_create_has_no_login_or_permission_gate(delivery):
    def denied():
        raise HTTPException(401, "must not be consulted")

    delivery.client.app.dependency_overrides[get_current_user] = denied
    response = delivery.client.post(
        BASE + "/collaboration_templates",
        json={
            "template_key": "custom-template",
            "template_version": "1",
            "owner_product_key": "todo",
            "name": "Custom template",
            "description": "",
            "dsl": 'single(candidates=["bot-a"])',
            "parameter_schema": {"parameters": {}},
            "required_capabilities": [],
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["data"] == {
        "template_record_id": 9,
        "revision": 1,
        "definition_digest": "digest-create",
        "created": True,
    }
    definition = delivery.template_service.create_record.await_args.args[0]
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
        CollaborationTemplateCreate,
    )

    assert definition == CollaborationTemplateCreate(
        template_key="custom-template",
        template_version="1",
        owner_product_key="todo",
        name="Custom template",
        description="",
        dsl='single(candidates=["bot-a"])',
        parameter_schema={"parameters": {}},
        required_capabilities=(),
    )


def test_collaboration_template_create_replay_returns_existing_row(delivery):
    def denied():
        raise HTTPException(401, "must not be consulted")

    delivery.client.app.dependency_overrides[get_current_user] = denied
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
        CollaborationTemplateCreateResult,
    )

    # Delivery only translates the service result; repository idempotency is
    # covered by the SQL safety test.
    delivery.template_service.create_record.return_value = (
        CollaborationTemplateCreateResult(9, 1, "digest-create", False)
    )

    response = delivery.client.post(
        BASE + "/collaboration_templates",
        json={
            "template_key": "custom-template",
            "template_version": "1",
            "owner_product_key": "todo",
            "name": "Custom template",
            "description": "",
            "dsl": 'single(candidates=["bot-a"])',
            "parameter_schema": {"parameters": {}},
            "required_capabilities": [],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {
        "template_record_id": 9,
        "revision": 1,
        "definition_digest": "digest-create",
        "created": False,
    }


def test_collaboration_template_update_has_no_login_or_permission_gate(delivery):
    def denied():
        raise HTTPException(401, "must not be consulted")

    delivery.client.app.dependency_overrides[get_current_user] = denied
    response = delivery.client.patch(
        BASE + "/collaboration_templates/3",
        json={"expected_revision": 1, "description": "maintenance note"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {
        "template_record_id": 3,
        "revision": 2,
        "definition_digest": "digest-2",
    }
    changes = delivery.template_service.update_record.await_args.args[2]
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.template_admin import (
        CollaborationTemplatePatch,
    )

    assert changes == CollaborationTemplatePatch(description="maintenance note")


@pytest.mark.parametrize("path", [BASE + "/collets", LEGACY + "/collets"])
def test_explicit_mode_without_profile_delegates_on_both_product_routes(delivery, path):
    from agentclaw.community.core.task.context_collab.l4_context_primitives.collaboration_collet import (
        CollaborationCollet,
    )

    async def selected_collet(profile_id, content, *, collaboration):
        delivery.actors.append(current_actor_context())
        assert profile_id is None
        assert collaboration.selection == {
            "kind": "standard_mode",
            "mode": "CollabModeReact",
            "parameters": {},
        }
        return CollaborationCollet(11, content, "RUNNING", None)

    delivery.service.create_product_collet.side_effect = selected_collet
    response = delivery.client.post(
        path,
        json={
            "content": "explicit mode",
            "collaboration": {"mode": "CollabModeReact"},
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["product_profile_id"] is None
    assert data["execution_engine"] == "collaboration_dsl_v1"
    delivery.service.create_product_profile.assert_not_awaited()
    delivery.service.create_product_collet.assert_awaited_once()
    expected_actor = (
        ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_create"
        )
        if path == LEGACY + "/collets"
        else ActorContext(PrincipalRef("human", "authenticated-staff"), "api")
    )
    assert delivery.actors == [expected_actor]
