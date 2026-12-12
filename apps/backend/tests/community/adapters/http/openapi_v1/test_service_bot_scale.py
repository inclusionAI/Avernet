"""End-to-end HTTP, persistence, compensation, and boundary-log tests for scale."""

from __future__ import annotations

import logging
from typing import Annotated

import httpx
import pytest
from fastapi.testclient import TestClient

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.user_list.models import EntityUserListModel
from agentclaw.community.core.user_list.rules import format_bot_subject_entity_id
from agentclaw.community.core.user_list.server_managed import (
    SERVICE_BOT_SCALE_USER_LIST_TYPE,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.http_client import QUALIFIER_BAAS, HttpClient
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.endpoints.test_openapi_service_bot_scale import (
    _ACTOR,
    _BAAS_PUBLISH_ID,
    _BOT,
    _BOT_UUID,
    _ENTITY,
    seed_scale_bot,
)
from tests.community.endpoints.test_openapi_service_publications import _HEADERS
from tests.community.framework import http_envelope_response

_PATH = f"/openapi/v1/bots/{_BOT}/lifecycle/scale"


def _post(
    client: TestClient,
    *,
    body: dict | None = None,
    entity: str | None = _ENTITY,
    extra_headers: dict[str, str] | None = None,
):
    params = {"user_id": _ACTOR}
    if entity is not None:
        params["entity_id"] = entity
    headers = {**_HEADERS, **(extra_headers or {})}
    return client.post(
        _PATH,
        params=params,
        headers=headers,
        json={"count": 2} if body is None else body,
    )


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"count": 0},
        {"count": -1},
        {"count": "2"},
        {"count": True},
        {"count": 1.5},
        {"count": 2, "cpu": 8},
    ],
)
def test_scale_rejects_invalid_body_or_unexposed_cpu_with_422(
    app_with_testing_modules, world, body
):
    seed_scale_bot(world)
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body=body)
    assert response.status_code == 422, response.text
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot["ext"]["service_bot_config"]["device_count"] == 1
    assert world.get(Annotated[HttpClient, QUALIFIER_BAAS]).calls_to("post") == []


@pytest.mark.parametrize("entity", [None, ""])
def test_scale_requires_explicit_entity_id(app_with_testing_modules, world, entity):
    seed_scale_bot(world)
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, entity=entity)
    assert response.status_code == 422, response.text


def test_scale_down_with_default_cpu_and_all_bot_type_succeeds(
    app_with_testing_modules, world
):
    seed_scale_bot(
        world,
        bot_ext={"service_bot_config": {"device_count": 3}},
        whitelist_entries=(("all", '{"capacity": 16}', ""),),
    )
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 1})
    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["per_instance_cpu"] == 2
    assert data["cpu_source"] == "default"
    assert data["required_cpu"] == 2
    assert data["capacity_cpu"] == 16
    assert data["target_count"] == 1
    assert data["baas_publish_id"] == _BAAS_PUBLISH_ID
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot["ext"]["service_bot_config"]["device_count"] == 1


def test_scale_prefers_service_bot_type_over_all_deterministically(
    app_with_testing_modules, world
):
    seed_scale_bot(
        world,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "8"}},
        whitelist_entries=(
            ("all", '{"capacity": 8}', ""),
            ("service", '{"capacity": "32c"}', ""),
        ),
    )
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 2})
    assert response.status_code == 202, response.text
    assert response.json()["data"]["capacity_cpu"] == 32


def test_scale_rejects_cross_env_or_user_subject_or_invalid_business_ext(
    app_with_testing_modules, world
):
    other_env = "prod" if get_current_env() != "prod" else "dev"
    seed_scale_bot(
        world,
        whitelist_entries=(("service", '{"capacity": 32}', other_env),),
    )
    # Insert a user-subject row with the same key in current env; must not match.
    with world.get(DatabasePlugin).orm_session() as session:
        session.add(
            EntityUserListModel(
                entity_id=format_bot_subject_entity_id(_BOT, _ENTITY),
                subject_type="user",
                bot_type="all",
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env=get_current_env(),
                business_ext='{"capacity": 64}',
            )
        )
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 2})
    assert response.status_code == 403, response.text
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot["ext"]["service_bot_config"]["device_count"] == 1
    assert world.get(Annotated[HttpClient, QUALIFIER_BAAS]).calls_to("post") == []


def test_scale_rejects_invalid_explicit_cpu_without_default_fallback(
    app_with_testing_modules, world
):
    seed_scale_bot(
        world,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "invalid"}},
        whitelist_entries=(("service", '{"capacity": 64}', ""),),
    )
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 2})
    assert response.status_code == 403, response.text
    assert world.get(Annotated[HttpClient, QUALIFIER_BAAS]).calls_to("post") == []


@pytest.mark.parametrize(
    ("kwargs", "expected_status"),
    [
        ({"engine": "teclaw"}, 409),
        ({"bot_type": "personal"}, 409),
        ({"publish_status": "draft"}, 409),
        ({"with_binding": False}, 409),
    ],
)
def test_scale_preflight_blocks_unsupported_engine_or_invalid_state(
    app_with_testing_modules, world, kwargs, expected_status
):
    seed_scale_bot(world, **kwargs)
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 2})
    assert response.status_code == expected_status, response.text
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot["ext"]["service_bot_config"]["device_count"] == 1
    assert world.get(Annotated[HttpClient, QUALIFIER_BAAS]).calls_to("post") == []


def test_scale_compensates_previous_device_count_on_baas_conflict(
    app_with_testing_modules, world
):
    def _conflict_post(path, **kwargs):
        del path, kwargs
        return http_envelope_response(
            code=1,
            message="Target count equals current count (3), no scaling needed",
        )

    seed_scale_bot(
        world,
        bot_ext={"service_bot_config": {"device_count": 1, "cpu": "8", "memory": "16"}},
        baas_post_override=_conflict_post,
    )
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 3})
    assert response.status_code == 409, response.text
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot["ext"]["service_bot_config"] == {
        "device_count": 1,
        "cpu": "8",
        "memory": "16",
    }


def test_scale_compensates_absent_device_count_key_on_baas_timeout(
    app_with_testing_modules, world
):
    def _timeout_post(path, **kwargs):
        del path, kwargs
        raise httpx.ReadTimeout("upstream timeout")

    seed_scale_bot(
        world,
        bot_ext={"service_bot_config": {"cpu": "8"}},
        baas_post_override=_timeout_post,
    )
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, body={"count": 2})
    assert response.status_code == 502, response.text
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    assert bot["ext"]["service_bot_config"] == {"cpu": "8"}
    assert "device_count" not in bot["ext"]["service_bot_config"]


def test_scale_logs_inbound_and_outbound_boundaries_without_leaking_credentials(
    app_with_testing_modules, world, caplog
):
    secret_headers = {
        "Authorization": "Bearer tok-auth-placeholder",
        "Cookie": "sid=cook-placeholder-val",
        "x-iam-token": "iam-tok-placeholder",
    }
    seed_scale_bot(world)
    with TestClient(app_with_testing_modules) as client:
        with caplog.at_level(logging.INFO):
            ok_resp = _post(client, body={"count": 4}, extra_headers=secret_headers)
            over_resp = _post(client, body={"count": 5}, extra_headers=secret_headers)

    assert ok_resp.status_code == 202, ok_resp.text
    assert over_resp.status_code == 403, over_resp.text
    logs = caplog.text
    for expected in (
        "service_publication.scale.request",
        "service_publication.scale.succeeded",
        "service_publication.scale.failed",
        "service_bot.scale_capacity.decision",
        "baas.scale_bot.request",
        "baas.scale_bot.succeeded",
        _BOT,
        _ENTITY,
        _BOT_UUID,
        "elapsed_ms=",
    ):
        assert expected in logs
    for forbidden in (
        "tok-auth-placeholder",
        "cook-placeholder-val",
        "iam-tok-placeholder",
        _HEADERS[next(iter(_HEADERS))],
    ):
        assert forbidden not in logs
