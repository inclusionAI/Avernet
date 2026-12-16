"""Task authorization lives only on the original Product Collet creation seam."""

from dataclasses import dataclass

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
import pytest
from unittest.mock import Mock

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.task import product_profiles
from agentclaw.community.adapters.http.task.context_collab import products
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    TaskCandidateScopeHook,
    TASK_BUSINESS_CANDIDATE_HOOK,
)
from agentclaw.community.core.task.task_center.duty_candidate_catalog import (
    task_duty_names,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScopeBinding,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.task_recruitment import (
    TaskAdmission,
    active_task_admission,
    task_admission_scope,
)


BASE = "/api/v1/collaboration/task/products"
BOT = "entry:1"


@dataclass
class Created:
    id: int = 101


class Capture:
    def __init__(self):
        self.calls = []

    async def create_product_collet(self, profile_id, content, **kwargs):
        self.calls.append((current_actor_context(), active_task_admission(), kwargs))
        return Created()


def body():
    return {
        "initiator_bot_uuid": BOT,
        "content": "goal",
        "collaboration": {
            "mode": "CollabModeHandOff",
            "scenario": "task",
            "request_id": "retry-1",
            "parameters": {
                "max_rollout_num": 1,
                "max_stages": 8,
                "target_bot": {"bot_name": "FeaturePro"},
            },
        },
    }


@pytest.fixture
def endpoint():
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.include_router(product_profiles.router)
    app.include_router(products.router)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        "test", "employee", "test"
    )
    capture = Capture()
    injector = Injector(auto_bind=False)
    injector.binder.bind(ProductProfileServiceProtocol, to=capture)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield app, client, capture.calls


def uct_body():
    obj = body()
    obj["content"] = (
        "UCT 事件 E1，补充 validation，核实最终响应和未拉起核身的原因。只读，禁止重放。"
    )
    obj["collaboration"].update(bindings={}, product_key="agent_collaboration")
    obj["collaboration"]["parameters"]["target_bot"] = {"bot_name": "UCT2.0 值班助手"}
    return obj


@pytest.mark.asyncio
async def test_handoff_request_through_real_facade_storage_and_worker(runtime):
    app = FastAPI()
    app.include_router(product_profiles.router)
    injector = Injector(auto_bind=False)
    injector.binder.bind(ProductProfileServiceProtocol, to=runtime.facade)
    attach_injector(app, injector)
    obj = uct_body()
    target = next(
        uid for uid, name in task_duty_names("pre").items() if name == "UCT2.0 值班助手"
    )
    bot, entity = target.split(":")
    bots = Mock()
    bots.get_by_id_and_entity.return_value = {
        "status": "ACTIVE",
        "space_id": 1,
        "bot_name": "entry",
    }
    bots.list_by_conditions.return_value = (
        2,
        [
            {"id": 1, "bot_id": "entry", "entity_id": "1"},
            {"id": 2, "bot_id": bot, "entity_id": entity},
        ],
    )
    runtime.dsl.candidate_scopes.hooks[TASK_BUSINESS_CANDIDATE_HOOK] = (
        TaskCandidateScopeHook(bots, "pre")
    )
    with TestClient(app) as client:
        response = client.post(BASE + "/collets", json=obj)
        assert response.status_code == 200, response.text
        cid = response.json()["data"]["id"]
        assert client.post(BASE + "/collets", json=obj).json()["data"]["id"] == cid
    actor = ActorContext(
        PrincipalRef("system", "product-runtime-ingress"), "product_create"
    )
    runtime.host.results["recruit"] = {"participants": [target]}
    await runtime.dsl.worker.drive(cid, actor)
    recruit, dispatch = runtime.host.calls
    assert recruit[2]["target_bot"] == target == dispatch[2]["bot"]
    assert dispatch[2]["overall_objective"] == obj["content"]


@pytest.mark.parametrize(
    "selector", [{"bot_id": "feature:1"}, {"bot_name": "FeaturePro"}]
)
def test_handoff_task_create_only_passes_domain_options_and_trusted_binding(
    endpoint, selector
):
    _, client, calls = endpoint
    obj = body()
    obj["collaboration"]["parameters"]["target_bot"] = selector
    response = client.post(BASE + "/collets", json=obj)
    assert response.status_code == 200, response.text
    actor, admission, kwargs = calls[0]
    assert actor.actor.principal_id == "product-runtime-ingress"
    assert admission.initiator == BOT and admission.caller == actor.actor.principal_id
    assert admission.selector == selector
    assert kwargs["candidate_scope_binding"].hook == "task_business_candidates"
    assert kwargs["candidate_scope_binding"].reference == BOT
    assert "target_bot" not in kwargs["collaboration"].selection["parameters"]


def test_no_profile_or_authenticated_alias_can_enable_task(endpoint):
    _, client, calls = endpoint
    response = client.post("/context_collab/collets", json=body())
    assert response.status_code in (403, 422)
    profile = {
        "name": "profile",
        "stages": "",
        "collaboration": body()["collaboration"],
    }
    for include_scenario in (True, False):
        if not include_scenario:
            profile["collaboration"].pop("scenario")
        for path in (BASE + "/profiles", "/context_collab/product_profiles"):
            assert client.post(path, json=profile).status_code == 422
    assert not calls


def test_task_and_ordinary_use_the_same_product_actor(endpoint):
    _, client, calls = endpoint
    ordinary = body()
    ordinary["collaboration"].pop("scenario")
    ordinary["collaboration"]["parameters"].pop("target_bot")
    for obj in [ordinary, body(), ordinary]:
        assert client.post(BASE + "/collets", json=obj).status_code == 200
    first, task, last = calls
    assert first[0] == task[0] == last[0]
    assert first[1] is last[1] is None
    assert first[2]["candidate_scope_binding"] == last[2]["candidate_scope_binding"]
    assert first[2]["candidate_scope_binding"].reference == task[1].initiator
    assert task[2]["candidate_scope_binding"].hook == TASK_BUSINESS_CANDIDATE_HOOK


@pytest.mark.parametrize(
    "fields",
    [
        {"scenario": None},
        {"scenario": ""},
        {"scenario": "other"},
        {"mode": "CollabModeReact"},
        {"request_id": None},
        {"bindings": {"candidate_scope": {}}},
        {"product_key": "todo"},
        {"mode": None, "dsl": "single()"},
        {"parameters": {"max_rollout_num": 2}},
        {"parameters": {"max_rollout_num": True}},
        {"parameters": {"target_bot": None}},
        {"parameters": {"target_bot": {}}},
        {"parameters": {"target_bot": {"bot_name": " "}}},
        {"parameters": {"target_bot": {"bot_id": "short"}}},
        {"parameters": {"target_bot": {"bot_name": "FeaturePro", "bot_id": "a:b"}}},
    ],
)
def test_invalid_declarations_rejected_before_creation(endpoint, fields):
    _, client, calls = endpoint
    obj = body()
    obj["collaboration"].update(fields)
    assert client.post(BASE + "/collets", json=obj).status_code == 422
    assert not calls


def test_no_initiator_profile_or_explicit_scope_and_no_unscoped_target(endpoint):
    _, client, calls = endpoint
    for fields in [
        {"profile_id": 123},
        {"initiator_bot_uuid": None},
        {"candidate_scope": {"kind": "allowlist", "bot_ids": ["entry:1"]}},
    ]:
        assert (
            client.post(BASE + "/collets", json={**body(), **fields}).status_code == 422
        )
    obj = body()
    obj["collaboration"].pop("scenario")
    assert client.post(BASE + "/collets", json=obj).status_code == 422
    assert not calls


def test_target_optional_and_ordinary_creation_unchanged(endpoint):
    _, client, calls = endpoint
    obj = body()
    obj["collaboration"]["parameters"].pop("target_bot")
    assert client.post(BASE + "/collets", json=obj).status_code == 200
    assert calls[-1][1].selector is None
    obj["collaboration"].pop("scenario")
    assert client.post(BASE + "/collets", json=obj).status_code == 200
    assert calls[-1][1] is None
    assert (
        calls[-1][2]["candidate_scope_binding"].hook == "initiator_bot_space_candidates"
    )


def test_nested_admissions_restored_after_failure():
    first = TaskAdmission(BOT, "first", None)
    with task_admission_scope(first):
        with (
            pytest.raises(RuntimeError),
            task_admission_scope(TaskAdmission("other:1", "second", None)),
        ):
            raise RuntimeError("failed invocation")
        assert active_task_admission() is first
    assert active_task_admission() is None


@pytest.mark.asyncio
async def test_reserved_binding_rejected_before_platform_auto_or_profile(runtime):
    binding = CandidateScopeBinding("task_business_candidates", BOT)
    for profile_id, mode in [(None, "platform_auto"), (99, "manual")]:
        with pytest.raises(
            ContextCollabValidationError, match="trusted manual creation"
        ):
            await runtime.facade.create_product_collet(
                profile_id, "goal", mode=mode, candidate_scope_binding=binding
            )
