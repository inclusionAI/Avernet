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
from agentclaw.community.core.service_bot.errors import (
    ServicePublicationConflictError,
    ServicePublicationRollbackConflictError,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    BotPublishService,
)
from agentclaw.community.core.service_bot.services.publish_exceptions import (
    BotPublishServiceError,
)
from tests.community.endpoints.test_openapi_service_publications import (
    _HEADERS,
    _OWNER,
    _seed_verifier,
)

_BOT = "bot-1"
_PUB = 7


def _seed_publication(world, status, ext=None):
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
        "status": status, "version": 2,
        "ext": ext or {},
    })


def _seed_success(world):
    _seed_publication(world, PublishStatus.SUCCESS.value)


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


@pytest.fixture
def rollback_rejected_client(app_with_testing_modules, world):
    """A FAILED online-gray publication whose domain can_rollback refuses.

    The rollback POST response must carry the domain reason (same family of
    text the can-rollback GET reports) instead of the generic envelope message.
    """
    _seed_publication(
        world,
        PublishStatus.FAILED.value,
        ext={"source_status": "online_pub"},
    )
    publish_service = world.get(BotPublishService)
    publish_service.can_rollback = lambda _pid: (
        False, "没有可回滚的目标版本（last_pub_id 为空）"
    )
    publish_service.rollback_publish = AsyncMock(
        side_effect=BotPublishServiceError(
            "无法回滚: 没有可回滚的目标版本（last_pub_id 为空）"
        )
    )
    with TestClient(app_with_testing_modules) as client:
        yield client


@pytest.fixture
def draft_rollback_client(app_with_testing_modules, world):
    """A DRAFT publication: rejected by the seam's status whitelist itself."""
    _seed_publication(world, PublishStatus.DRAFT.value)
    publish_service = world.get(BotPublishService)
    publish_service.rollback_publish = AsyncMock()
    with TestClient(app_with_testing_modules) as client:
        yield client


def test_rollback_route_409_carries_domain_reason(rollback_rejected_client):
    pub_id = _pub_id(rollback_rejected_client)
    response = rollback_rejected_client.post(
        f"/openapi/v1/bots/{_BOT}/lifecycle/{pub_id}/rollback",
        params={"user_id": _OWNER, "owner_id": _OWNER},
        headers=_HEADERS,
    )
    assert response.status_code == 409, response.text
    body = response.json()
    assert "last_pub_id" in body["message"], body


def test_rollback_route_409_whitelist_names_current_status(draft_rollback_client):
    pub_id = _pub_id(draft_rollback_client)
    response = draft_rollback_client.post(
        f"/openapi/v1/bots/{_BOT}/lifecycle/{pub_id}/rollback",
        params={"user_id": _OWNER, "owner_id": _OWNER},
        headers=_HEADERS,
    )
    assert response.status_code == 409, response.text
    body = response.json()
    assert "only SUCCESS or FAILED" in body["message"], body
    assert "current: draft" in body["message"], body


def test_rollback_route_masks_non_admin_as_not_found(rollback_client):
    """The authorization refusal happens before any state check: a caller below
    ADMIN gets the masked 404 (the permission gate runs ahead of the facade)."""
    import time

    import jwt

    from agentclaw.community.adapters.http.openapi_v1.dependencies import (
        PRINCIPAL_HEADER,
    )
    from tests.community.endpoints.test_openapi_service_publications import _KEY

    now = int(time.time())
    other_headers = {
        PRINCIPAL_HEADER: jwt.encode(
            {
                "iss": "gateway",
                "aud": "backend",
                "iat": now,
                "exp": now + 3600,
                "principals": [
                    {
                        "type": "user",
                        "subject": {"id": "another-user", "username": "other@example.test"},
                    }
                ],
            },
            _KEY,
            algorithm="HS256",
        )
    }
    pub_id = _pub_id(rollback_client)
    response = rollback_client.post(
        f"/openapi/v1/bots/{_BOT}/lifecycle/{pub_id}/rollback",
        params={"user_id": "another-user", "owner_id": _OWNER},
        headers=other_headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["data"] is None


def test_rollback_conflict_error_stays_in_conflict_family():
    """Envelope fallback contract: if the route-level catch is ever bypassed, the
    rollback conflict must still map through the conflict family's fixed 409
    response (never fall through to an unmapped 500)."""
    assert issubclass(
        ServicePublicationRollbackConflictError, ServicePublicationConflictError
    )
    from starlette.requests import Request

    from agentclaw.community.adapters.http.openapi_v1.responses import (
        mapped_error_response,
    )

    request = Request(
        {"type": "http", "method": "POST", "path": "/x", "headers": [],
         "query_string": b""}
    )
    response = mapped_error_response(
        ServicePublicationRollbackConflictError("publication cannot be rolled back"),
        request,
    )
    assert response is not None
    assert response.status_code == 409
