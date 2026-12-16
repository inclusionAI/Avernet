"""Task authorization lives only on the original Product Collet creation seam."""

from dataclasses import dataclass
import json
import secrets
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
import jwt
import pytest
from unittest.mock import Mock

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.task import commission_a2a_auth, product_profiles
from agentclaw.community.adapters.http.task.context_collab import products
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.gateway_principal import PrincipalVerifierConfig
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
    TaskRecruitmentPolicy,
    active_task_admission,
    task_admission_scope,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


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
def gateway(monkeypatch):
    config = PrincipalVerifierConfig(secrets.token_hex(32), "backend", "gateway")
    monkeypatch.setattr(
        commission_a2a_auth, "get_principal_verifier_config", lambda: config
    )

    def headers(**updates):
        now = int(time.time())
        bot = dict(
            tenant=get_current_avernet_tenant(),
            bot_uuid=BOT,
            owner_id="owner",
            app_id=17,
            agent_code="duty",
        )
        bot.update(updates)
        claims = {
            "iss": config.issuer,
            "aud": config.audience,
            "iat": now,
            "exp": now + 60,
            "principals": [{"type": "bot", "tenant": bot["tenant"], "bot": bot}],
        }
        return {
            "X-Avernet-Principal": jwt.encode(
                claims, config.signing_key, algorithm="HS256"
            )
        }

    return headers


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


@pytest.fixture(autouse=True)
def isolate_policy(monkeypatch):
    monkeypatch.delenv("AGENTCLAW_TASK_RECRUITMENT", raising=False)


def enable(monkeypatch):
    grant = (get_current_avernet_tenant(), get_current_env(), 17, "duty", BOT)
    monkeypatch.setenv(
        "AGENTCLAW_TASK_RECRUITMENT", json.dumps({"enabled": True, "grants": [grant]})
    )
    return grant


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "bad",
        "null",
        '{"enabled":true}',
        '{"enabled":true,"grants":[["t","pre",true,"agent","a:1"]]}',
    ],
)
def test_invalid_task_configuration_keeps_task_disabled(raw):
    assert not TaskRecruitmentPolicy.from_deployment(raw).enabled


def uct_body():
    obj = body()
    obj["content"] = (
        "UCT 事件 E1，补充 validation，核实最终响应和未拉起核身的原因。只读，禁止重放。"
    )
    obj["collaboration"].update(bindings={}, product_key="agent_collaboration")
    obj["collaboration"]["parameters"]["target_bot"] = {"bot_name": "UCT2.0 值班助手"}
    return obj


@pytest.mark.asyncio
async def test_signed_request_through_real_facade_storage_and_worker(
    runtime, gateway, monkeypatch
):
    app = FastAPI()
    app.include_router(product_profiles.router)
    injector = Injector(auto_bind=False)
    injector.binder.bind(ProductProfileServiceProtocol, to=runtime.facade)
    attach_injector(app, injector)
    enable(monkeypatch)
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
        response = client.post(BASE + "/collets", json=obj, headers=gateway())
        assert response.status_code == 200, response.text
        cid = response.json()["data"]["id"]
        assert (
            client.post(BASE + "/collets", json=obj, headers=gateway()).json()["data"][
                "id"
            ]
            == cid
        )
        monkeypatch.delenv("AGENTCLAW_TASK_RECRUITMENT")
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
def test_signed_task_create_only_passes_domain_options_and_trusted_binding(
    endpoint, gateway, selector, monkeypatch
):
    _, client, calls = endpoint
    grant = enable(monkeypatch)
    obj = body()
    obj["collaboration"]["parameters"]["target_bot"] = selector
    response = client.post(BASE + "/collets", json=obj, headers=gateway())
    assert response.status_code == 200, response.text
    actor, admission, kwargs = calls[0]
    assert actor.actor.principal_id == "product-runtime-ingress"
    assert admission.initiator == BOT and json.loads(admission.caller) == list(grant)
    assert admission.selector == selector
    assert kwargs["candidate_scope_binding"].hook == "task_business_candidates"
    assert kwargs["candidate_scope_binding"].reference == BOT
    assert "target_bot" not in kwargs["collaboration"].selection["parameters"]


def test_no_profile_or_authenticated_alias_can_enable_task(
    endpoint, gateway, monkeypatch
):
    _, client, calls = endpoint
    enable(monkeypatch)
    response = client.post("/context_collab/collets", json=body(), headers=gateway())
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
            assert client.post(path, json=profile, headers=gateway()).status_code == 422
    assert not calls


def test_scope_disabled_by_default_and_gateway_identity_bound_to_single_grant(
    endpoint, gateway, monkeypatch
):
    _, client, calls = endpoint
    assert (
        client.post(BASE + "/collets", json=body(), headers=gateway()).status_code
        == 403
    )
    grant = enable(monkeypatch)
    for headers in ({}, {"X-Avernet-Principal": "invalid"}):
        assert (
            client.post(BASE + "/collets", json=body(), headers=headers).status_code
            == 401
        )
    for fields in [
        dict(tenant="unrelated"),
        dict(app_id=18),
        dict(agent_code="untrusted"),
        dict(bot_uuid="other:2"),
    ]:
        assert (
            client.post(
                BASE + "/collets", json=body(), headers=gateway(**fields)
            ).status_code
            == 403
        )
    obj = body()
    obj["initiator_bot_uuid"] = "other:2"
    monkeypatch.setenv(
        "AGENTCLAW_TASK_RECRUITMENT",
        json.dumps(
            {"enabled": True, "grants": [grant, (*grant[:2], 18, "other", "other:2")]}
        ),
    )
    assert (
        client.post(BASE + "/collets", json=obj, headers=gateway()).status_code == 403
    )
    assert (
        client.post(
            BASE + "/collets", json=obj, headers=gateway(bot_uuid="other:2")
        ).status_code
        == 403
    )
    assert not calls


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
def test_invalid_declarations_rejected_before_creation(
    endpoint, gateway, fields, monkeypatch
):
    _, client, calls = endpoint
    enable(monkeypatch)
    obj = body()
    obj["collaboration"].update(fields)
    assert (
        client.post(BASE + "/collets", json=obj, headers=gateway()).status_code == 422
    )
    assert not calls


def test_no_initiator_profile_or_explicit_scope_and_no_unscoped_target(
    endpoint, gateway, monkeypatch
):
    _, client, calls = endpoint
    enable(monkeypatch)
    for fields in [
        {"profile_id": 123},
        {"initiator_bot_uuid": None},
        {"candidate_scope": {"kind": "allowlist", "bot_ids": ["entry:1"]}},
    ]:
        assert (
            client.post(
                BASE + "/collets", json={**body(), **fields}, headers=gateway()
            ).status_code
            == 422
        )
    obj = body()
    obj["collaboration"].pop("scenario")
    assert (
        client.post(BASE + "/collets", json=obj, headers=gateway()).status_code == 422
    )
    assert not calls


def test_target_optional_and_ordinary_creation_unchanged(
    endpoint, gateway, monkeypatch
):
    _, client, calls = endpoint
    enable(monkeypatch)
    obj = body()
    obj["collaboration"]["parameters"].pop("target_bot")
    assert (
        client.post(BASE + "/collets", json=obj, headers=gateway()).status_code == 200
    )
    assert calls[-1][1].selector is None
    obj["collaboration"].pop("scenario")
    policy_read = Mock(side_effect=AssertionError("ordinary creation read task policy"))
    monkeypatch.setattr(TaskRecruitmentPolicy, "from_deployment", policy_read)
    assert client.post(BASE + "/collets", json=obj).status_code == 200
    policy_read.assert_not_called()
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
