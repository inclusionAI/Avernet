"""Real repository-backed endpoint tests for OpenAPI service-Bot scaling."""

from __future__ import annotations

from typing import Annotated

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.repository.protocols.identity import (
    UserListRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.system_config import SystemConfigService
from agentclaw.community.core.user_list.rules import format_bot_subject_entity_id
from agentclaw.community.core.user_list.server_managed import (
    SERVICE_BOT_SCALE_USER_LIST_TYPE,
)
from agentclaw.community.plugin_api.http_client import QUALIFIER_BAAS, HttpClient
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.endpoints.test_openapi_service_publications import (
    _HEADERS,
    _seed_verifier,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
    http_envelope_response,
)

_BOT = "scale-service-bot"
_ENTITY = "scale-entity"
_ACTOR = "lifecycle-owner"
_BOT_UUID = "BOT-ONLINE-SCALE-1"
_BAAS_PUBLISH_ID = 901
_PATH = "/openapi/v1/bots/{bot_id}/lifecycle/scale"


def seed_scale_bot(
    world,
    *,
    bot_ext: dict | None = None,
    engine: str = "openclaw",
    bot_type: str = "service",
    publish_status: str = "success",
    with_binding: bool = True,
    whitelist_entries: tuple[tuple[str, str | None, str], ...] = (
        ("service", '{"capacity": 32}', ""),
    ),
    baas_post_override=None,
    seed_verifier: bool = True,
) -> dict:
    """Seed one service Bot, online binding, publication, allowlist, and BaaS stub."""
    if seed_verifier:
        _seed_verifier(world)
    env = get_current_env()
    sys_cfg = world.get(SystemConfigService)
    try:
        sys_cfg.create_category(
            category="system",
            category_name="System",
            description="endpoint test",
            env=env,
            operator="endpoint-test",
        )
    except Exception:
        pass
    sys_cfg.set_config(
        category="system",
        config_key="baas_template_uid_routing_config",
        config_value={
            "version": "test-1",
            "selectors": [{"engine": "openclaw", "template_uid": "test_openclaw"}],
            "templates": {
                "test_openclaw": {"template_uuid": "TEMPLATE-test-openclaw-001"},
            },
        },
        env=env,
        operator="endpoint-test",
    )
    binding_repo = world.get(DeviceBindingRepository)
    binding_id = None
    if with_binding:
        binding_id = binding_repo.insert_binding(
            entity_id=_ENTITY,
            entity_type="staff",
            device_id=_BOT_UUID,
            device_provider="baas" if engine != "teclaw" else "teclaw",
            env=env,
            device_props={},
            status="ACTIVE",
            apply_reason="seed-scale",
            applied_by=_ACTOR,
        )

    bot = world.get(BotRepository).insert(
        {
            "bot_id": _BOT,
            "bot_name": "Scale Service Bot",
            "owner_id": _ACTOR,
            "entity_id": _ENTITY,
            "entity_type": "user",
            "creator_id": _ACTOR,
            "bot_type": bot_type,
            "status": "ACTIVE",
            "active_engine": engine,
            "ext": bot_ext
            if bot_ext is not None
            else {
                "service_bot_config": {
                    "device_count": 1,
                    "cpu": "8",
                    "memory": "16",
                    "disk": "100",
                    "should_approval": True,
                }
            },
        }
    )

    pub_ext = {"binding": {"online": binding_id}} if binding_id is not None else {}
    pub = world.get(BotPublishRepositoryProtocol).insert(
        {
            "source_bot_pk": bot["id"],
            "source_bot_id": _BOT,
            "publish_bot_id": f"{_BOT}-online",
            "name": "Online Publication",
            "owner_id": _ACTOR,
            "permission_owner": _ACTOR,
            "status": publish_status,
            "version": 2,
            "ext": pub_ext,
        }
    )

    user_list_repo = world.get(UserListRepositoryProtocol)
    key = format_bot_subject_entity_id(_BOT, _ENTITY)
    for wl_bot_type, business_ext, wl_env in whitelist_entries:
        user_list_repo.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env=wl_env or env,
            subject_type="bot",
            bot_type=wl_bot_type,
            business_ext=business_ext,
        )

    baas_http = world.get(Annotated[HttpClient, QUALIFIER_BAAS])
    baas_http.set_override(
        "get",
        lambda path, **kwargs: http_envelope_response({"items": []}),
    )
    if baas_post_override is not None:
        baas_http.set_override("post", baas_post_override)
    else:
        def _post(path, **kwargs):
            if path == f"/api/v1/bots/{_BOT_UUID}/scale":
                target_count = (kwargs.get("json") or {}).get("target_count")
                return http_envelope_response(
                    {
                        "bot_uuid": _BOT_UUID,
                        "publish_id": _BAAS_PUBLISH_ID,
                        "target_count": target_count,
                    }
                )
            return http_envelope_response({})

        baas_http.set_override("post", _post)

    return {"bot": bot, "publication": pub, "binding_id": binding_id}


def _assert_scaled_state(response, world) -> None:
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot is not None
    sbc = bot["ext"]["service_bot_config"]
    assert sbc == {
        "device_count": 4,
        "cpu": "8",
        "memory": "16",
        "disk": "100",
        "should_approval": True,
    }
    baas_http = world.get(Annotated[HttpClient, QUALIFIER_BAAS])
    scale_calls = [
        call
        for call in baas_http.calls_to("post")
        if call.args and call.args[0] == f"/api/v1/bots/{_BOT_UUID}/scale"
    ]
    assert len(scale_calls) == 1
    assert scale_calls[0].kwargs["json"]["target_count"] == 4
    assert response.json()["data"]["baas_publish_id"] == _BAAS_PUBLISH_ID


def _assert_unchanged_bot_ext(_response, world) -> None:
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot is not None
    assert bot["ext"]["service_bot_config"]["device_count"] == 1
    baas_http = world.get(Annotated[HttpClient, QUALIFIER_BAAS])
    assert baas_http.calls_to("post") == []


endpoint_test(
    method="POST",
    path=_PATH,
    scenario="happy_scale_within_capacity",
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={"user_id": _ACTOR, "entity_id": _ENTITY},
        headers=_HEADERS,
        json_body={"count": 4},
    ),
    seed=seed_scale_bot,
    expect=ExpectSuccess(
        status=202,
        json_contains={
            "data": {
                "bot_id": _BOT,
                "entity_id": _ENTITY,
                "bot_uuid": _BOT_UUID,
                "target_count": 4,
                "per_instance_cpu": 8,
                "cpu_source": "bot_config",
                "required_cpu": 32,
                "capacity_cpu": 32,
                "baas_publish_id": _BAAS_PUBLISH_ID,
                "accepted": True,
            }
        },
    ),
    extra_assertions=[_assert_scaled_state],
)(lambda: None)


endpoint_test(
    method="POST",
    path=_PATH,
    scenario="error_not_in_whitelist_forbidden",
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={"user_id": _ACTOR, "entity_id": _ENTITY},
        headers=_HEADERS,
        json_body={"count": 2},
    ),
    seed=lambda world: seed_scale_bot(world, whitelist_entries=()),
    expect=ExpectError(status=403, json_contains={"data": None}),
    extra_assertions=[_assert_unchanged_bot_ext],
)(lambda: None)


endpoint_test(
    method="POST",
    path=_PATH,
    scenario="error_capacity_exceeded_forbidden",
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={"user_id": _ACTOR, "entity_id": _ENTITY},
        headers=_HEADERS,
        json_body={"count": 5},
    ),
    seed=seed_scale_bot,
    expect=ExpectError(status=403, json_contains={"data": None}),
    extra_assertions=[_assert_unchanged_bot_ext],
)(lambda: None)
