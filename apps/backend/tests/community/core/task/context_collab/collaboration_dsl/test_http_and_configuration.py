from types import SimpleNamespace
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
from pydantic import ValidationError
import pytest

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.task.product_profiles import router
from agentclaw.community.adapters.http.task.product_rollout_schemas import (
    RolloutQueryResponse,
)
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.di.modules.task.collaboration_dsl import (
    DslPlatformConfiguration,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff import (
    SkillBinding,
    HandoffSkillBindings,
)


@pytest.fixture
def client(runtime):
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        "test", "creator", "test"
    )
    injector = Injector(auto_bind=False)
    injector.binder.bind(ProductProfileServiceProtocol, to=runtime.facade)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield client


BASE = "/api/v1/collaboration/task/products"


def wire_dsl(source):
    return {"dsl": source, "product_key": "todo"}


def test_original_urls_support_dsl_defaults_overrides_and_first_head_pointer(
    client, runtime
):
    response = client.post(
        BASE + "/profiles",
        json={
            "name": "http-dsl",
            "stages": "",
            "collaboration": wire_dsl(
                'multi_rollout(single(candidates=["bot-a"]),max_rollout_num=2)'
            ),
        },
    )
    assert response.status_code == 200, response.text
    profile = response.json()["data"]
    assert profile["execution_engine"] == "collaboration_dsl_v1"
    response = client.post(
        BASE + "/collets", json={"profile_id": profile["id"], "content": "goal"}
    )
    assert response.status_code == 200, response.text
    collet = response.json()["data"]
    response = client.get(
        f"{BASE}/collets/{collet['id']}/rollouts", params={"all_rollout": "false"}
    )
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert len(body["rollouts"]) == 2
    assert body["current_rollout_id"] == body["rollouts"][0]["rollout_id"]
    assert "multi_rollout_control" not in body
    root = body["rollouts"][0]["rollout_id"]
    response = client.post(
        f"{BASE}/rollouts/{root}/interactive",
        json={
            "interactive_uuid": "change",
            "interactive_context": json.dumps(
                {"kind": "rollout", "objective": "new goal"}
            ),
        },
    )
    assert response.status_code == 200, response.text
    history = client.get(f"{BASE}/collets/{collet['id']}/rollouts").json()["data"]
    assert len(history["rollouts"]) == 3


@pytest.mark.parametrize(
    "collaboration",
    [{}, {"engine": "legacy"}, {"mode": None, "dsl": None}],
)
def test_invalid_collaboration_is_rejected_at_existing_http_boundary(
    client, collaboration
):
    response = client.post(
        BASE + "/profiles",
        json={"name": "invalid", "stages": "", "collaboration": collaboration},
    )
    assert response.status_code == 422, response.text


def test_response_schema_requires_current_and_rejects_mixed_engines():
    with pytest.raises(ValidationError):
        RolloutQueryResponse(
            rollouts=[{"id": 1}],
            revision=1,
            stopped=False,
            current_rollout_id=None,
        )
    with pytest.raises(ValidationError):
        RolloutQueryResponse(
            rollouts=[{"execution_engine": "collaboration_dsl_v1"}, {"id": 1}],
            revision=1,
            stopped=False,
            current_rollout_id=1,
        )
    response = RolloutQueryResponse(
        rollouts=[{"execution_engine": "collaboration_dsl_v1"}],
        revision=1,
        stopped=False,
        current_rollout_id=1,
    )
    assert response.current_rollout_id == 1
    # Pending platform_auto Collets have no rollout yet and retain a null pointer.
    response = RolloutQueryResponse(
        rollouts=[],
        revision=1,
        stopped=False,
        current_rollout_id=None,
    )
    assert response.current_rollout_id is None


def test_platform_config_strict_lazy_document_and_required_skill_resolution(runtime):
    calls = []
    data = {
        "handoff_skills": {
            b.operation: {"skill_name": b.skill_name}
            for b in runtime.settings.skills.bindings
        },
    }
    row = SimpleNamespace(
        config_type="single_string", config_value=json.dumps(json.dumps(data))
    )

    def get(**kwargs):
        calls.append(kwargs)
        return row

    config = DslPlatformConfiguration(SimpleNamespace(get_by_name=get))
    assert not calls
    assert len(config.settings().skills.for_task(True)) == 4
    assert config.settings().skills.for_task(False) == [
        b.to_dict()
        for b in runtime.settings.skills.bindings
        if b.operation != "plan_next"
    ]
    assert len(calls) == 2
    row.config_type = "string_list"
    with pytest.raises(Invalid):
        config.settings()


def test_historical_skill_names_keep_exact_identity_conflict_validation(runtime):
    bindings = tuple(
        SkillBinding(b.operation, "shared-skill", "1", "center://test/shared")
        for b in runtime.settings.skills.bindings
    )
    assert len(HandoffSkillBindings(bindings).for_task(False)) == 3
    with pytest.raises(Invalid):
        HandoffSkillBindings(
            (
                bindings[0],
                SkillBinding(
                    "report_final", "shared-skill", "2", "center://test/shared"
                ),
                bindings[2],
            )
        )


def test_dsl_profile_metadata_lifecycle_uses_existing_patch_route(client):
    selection = wire_dsl('single(candidates=["bot-a"])')
    response = client.post(
        BASE + "/profiles",
        json={"name": "editable-metadata", "stages": "", "collaboration": selection},
    )
    profile = response.json()["data"]
    response = client.patch(
        f"{BASE}/profiles/{profile['id']}",
        json={"name": "renamed", "description": "metadata only", "status": "OFFLINE"},
    )
    assert response.status_code == 200, response.text
    updated = response.json()["data"]
    assert (
        updated["name"] == "renamed"
        and updated["description"] == "metadata only"
        and updated["status"] == "OFFLINE"
    )
    assert updated["definition"] == profile["definition"]
    response = client.post(
        BASE + "/collets",
        json={
            "profile_id": profile["id"],
            "content": "cannot revive offline profile",
            "collaboration": selection,
        },
    )
    assert response.status_code == 409, response.text


@pytest.mark.parametrize("installed", [False, True])
def test_dsl_di_installs_only_declared_candidate_hooks(runtime, installed):
    from agentclaw.community.plugin_api.database import DatabasePlugin
    from agentclaw.community.core.task.context_collab.collaboration import (
        CollaborationHost,
        CandidateScope,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        CandidateScopePolicy,
        PUBLIC_BINDING,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
        ProductRuntimeAuthorization,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
        DslProductRuntime,
    )
    from agentclaw.community.di.modules.task.collaboration_dsl import (
        CollaborationDslModule,
    )
    from .fixtures import install_candidate_hook, TEST_BINDING

    h = runtime
    policy = install_candidate_hook(h)
    injector = Injector(auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.storage.db)
    injector.binder.bind(ProductRuntimeAuthorization, to=h.storage.authorization)
    injector.binder.bind(CollaborationHost, to=h.host)
    if installed:
        injector.binder.bind(CandidateScopePolicy, to=policy)
    injector.binder.install(CollaborationDslModule())
    dsl = injector.get(DslProductRuntime)
    assert dsl.worker.candidate_scopes is dsl.candidate_scopes
    assert dsl.candidate_scopes.resolve(PUBLIC_BINDING, h.actor) == CandidateScope(
        "public"
    )
    if installed:
        assert (
            dsl.candidate_scopes.resolve(TEST_BINDING, h.actor)
            == h.candidate_hook.scope
        )
        assert h.candidate_hook.calls
    else:
        with pytest.raises(Invalid, match="hook is not installed"):
            dsl.candidate_scopes.resolve(TEST_BINDING, h.actor)


def test_http_caller_cannot_override_server_side_candidate_hook(client):
    response = client.post(
        BASE + "/collets",
        json={
            "profile_id": 1,
            "content": "goal",
            "candidate_scope_binding": {"hook": "public", "reference": ""},
        },
    )
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("mode", ["CollabModeReact", "CollabModeHandOff"])
@pytest.mark.parametrize("profile_field", [{}, {"profile_id": None}])
def test_http_explicit_mode_creates_collet_without_any_profile(
    client, runtime, mode, profile_field
):
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ProductProfileRow,
        ColletRow,
    )

    payload = {
        **profile_field,
        "content": "explicit task",
        "collaboration": {"mode": mode, "request_id": "direct-mode-http"},
    }
    response = client.post(BASE + "/collets", json=payload)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["product_profile_id"] is None
    assert data["execution_engine"] == "collaboration_dsl_v1"
    assert data["status"] == "RUNNING"
    with runtime.storage.transaction() as session:
        assert runtime.storage.query(session, ProductProfileRow).count() == 0
        assert runtime.storage.query(session, ColletRow).count() == 1
    replay = client.post(BASE + "/collets", json=payload)
    assert replay.json()["data"]["id"] == data["id"]
    heads = client.get(
        f"{BASE}/collets/{data['id']}/rollouts", params={"all_rollout": False}
    )
    assert heads.status_code == 200, heads.text
    assert len(heads.json()["data"]["rollouts"]) == 1
    with runtime.storage.transaction() as session:
        assert runtime.storage.query(session, ProductProfileRow).count() == 0
        assert runtime.storage.query(session, ColletRow).count() == 1


@pytest.mark.parametrize(
    "collaboration", [None, {}, {"dsl": 'single(candidates=["bot-a"])'}]
)
def test_http_profile_omission_requires_standard_mode(client, collaboration):
    response = client.post(
        BASE + "/collets", json={"content": "goal", "collaboration": collaboration}
    )
    assert response.status_code == 422, response.text
