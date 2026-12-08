"""HTTP route coverage for the success-regret rollback OpenAPI routes.

Covers the route handler bodies (``router.py`` lines that the declarative
stand-in coverage gate does not execute) by hitting the real ASGI routes with
a TestClient: GET .../can-rollback and POST .../rollback. The facade is bound
to a mock so the route wiring (grant-check deps, path params, envelope/accepted
shaping, ADMIN resolve) is exercised without a real domain rollback.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    BotPublishService,
)
from tests.community.endpoints.test_openapi_service_publications import (
    _HEADERS,
    _OWNER,
    _seed_verifier,
)

_BOT = "bot-1"
_PUB = 7


def _seed_success(world):
    _seed_verifier(world)
    bots = world.get(BotRepository)
    bot = bots.insert({
        "bot_id": _BOT, "bot_name": "Rollback Bot", "owner_id": _OWNER,
        "entity_id": _OWNER, "entity_type": "user", "creator_id": _OWNER,
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw",
    })
    world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"], "source_bot_id": _BOT,
        "publish_bot_id": _BOT + "-entity", "name": "Rollback publication",
        "owner_id": _OWNER, "permission_owner": _OWNER,
        "status": PublishStatus.SUCCESS.value, "version": 2,
        "ext": {},
    })


@pytest.fixture
def rollback_client(app_with_testing_modules, world):
    _seed_success(world)
    publish_service = world.get(BotPublishService)
    publish_service.can_rollback = lambda _pid: (True, "可以回滚")
    publish_service.rollback_publish = AsyncMock(
        return_value={
            "rolled_back_publish_id": _PUB,
            "target_publish_id": 1,
            "target_version": 1,
            "target_status": "online_pub",
            "deploy_status": "online_pub",
            "deploy_message": "Rollback publish submitted",
        }
    )
    with TestClient(app_with_testing_modules) as client:
        yield client


def _pub_id(rollback_client):
    # The insert assigns an auto id; read it back from the lifecycle list.
    response = rollback_client.get(
        f"/openapi/v1/bots/{_BOT}/lifecycle",
        params={"user_id": _OWNER, "owner_id": _OWNER},
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.text
    items = response.json()["data"]["items"]
    return items[0]["publication_id"]


def test_can_rollback_route_returns_envelope(rollback_client):
    pub_id = _pub_id(rollback_client)
    response = rollback_client.get(
        f"/openapi/v1/bots/{_BOT}/lifecycle/{pub_id}/can-rollback",
        params={"user_id": _OWNER, "owner_id": _OWNER},
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 200000
    assert body["data"]["can_rollback"] is True


def test_rollback_route_returns_accepted_envelope(rollback_client):
    pub_id = _pub_id(rollback_client)
    response = rollback_client.post(
        f"/openapi/v1/bots/{_BOT}/lifecycle/{pub_id}/rollback",
        params={"user_id": _OWNER, "owner_id": _OWNER},
        headers=_HEADERS,
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["data"]["target_publish_id"] == 1

