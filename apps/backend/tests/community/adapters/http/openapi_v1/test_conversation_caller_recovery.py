"""Signed-principal HTTP contracts for self-scoped Caller health and recovery."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.openapi_v1.bots.router import router
from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER, require_principal
from agentclaw.community.api.bot_app_grant_service import BotAppGrantServiceProtocol
from agentclaw.community.api.engine_runtime_service import EngineRuntimeRelayProtocol
from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
from agentclaw.community.api.human_bot_friendship_service import HumanBotFriendshipServiceProtocol
from agentclaw.community.core.bot_chat.bcn_friendship import FriendshipSourceUnavailableError
from agentclaw.community.core.bot_management.services.bot_service import BotNotFoundError as ManagedBotNotFoundError
from agentclaw.community.core.engine_runtime.models import BotFacts
from agentclaw.community.core.expert_chat.errors import (
    BotNotFoundError, BotNotActiveError, BotNotPublishedError, ChatPermissionError,
    CallerLifecycleBusyError,
    ConnectionError as ChatConnectionError,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.service_bot.baas_service_errors import BaasServiceError
from tests.community.adapters.http.openapi_v1.conftest import SeamBots, mount_public_error_handlers
from tests.community.adapters.http.openapi_v1.test_principal_seam import mint, signing_key  # noqa: F401

BOT = "conversation-caller"
OWNER = "owner"
HUMAN = "human"
BASE = f"/openapi/v1/bots/{BOT}/caller-instance"
STATUS = BASE + "/conversation-status"
RESTART = BASE + "/restart"
HEALTH = {"exists": True, "alive": False, "preparing": False}


@pytest.fixture
def recovery_client():
    relay = MagicMock(spec=EngineRuntimeRelayProtocol)
    relay.resolve_bot_off_loop = AsyncMock(return_value=BotFacts(
        bot_id=BOT, owner_id=OWNER, bot_type="service", active_engine="openclaw",
        call_type="caller",
    ))
    friendships = MagicMock(spec=HumanBotFriendshipServiceProtocol)
    friendships.is_friend.return_value = True
    expert = MagicMock(spec=ExpertChatServiceProtocol)
    expert.observe_conversation_caller = AsyncMock(return_value=HEALTH)
    expert.recover_caller_instance = AsyncMock(return_value=True)
    app = mount_public_error_handlers(FastAPI())
    app.include_router(router, dependencies=[Depends(require_principal)])
    injector = Injector()
    injector.binder.bind(EngineRuntimeRelayProtocol, to=relay)
    injector.binder.bind(HumanBotFriendshipServiceProtocol, to=friendships)
    injector.binder.bind(ExpertChatServiceProtocol, to=expert)
    injector.binder.bind(BotAppGrantServiceProtocol, to=MagicMock())
    injector.binder.bind(BotRepository, to=SeamBots())
    attach_injector(app, injector)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, relay, friendships, expert


def request(client, method, path, *, poll=False, user=HUMAN):
    params = {"user_id": user, "entity_id": OWNER}
    if method == "POST":
        params["poll"] = str(poll).lower()
    return client.request(
        method, path, params=params,
        headers={PRINCIPAL_HEADER: mint(user_id=HUMAN)},
    )


@pytest.mark.parametrize("method,path", [("GET", STATUS), ("POST", RESTART)])
def test_friend_fallback_targets_authenticated_subject(recovery_client, method, path):
    client, relay, friendships, expert = recovery_client
    relay.resolve_bot_off_loop.side_effect = ManagedBotNotFoundError("not an operator")
    response = request(client, method, path)
    assert response.status_code == 200, response.text
    relay.resolve_bot_off_loop.assert_awaited_once_with(BOT, OWNER, HUMAN)
    args = friendships.is_friend.call_args.kwargs
    assert (args["human_id"], args["bot_id"], args["owner_id"]) == (HUMAN, BOT, OWNER)
    if method == "GET":
        assert response.json()["data"] == HEALTH
        expert.observe_conversation_caller.assert_awaited_once_with(user_id=HUMAN, bot_id=BOT, owner_id=OWNER)
        expert.recover_caller_instance.assert_not_awaited()
    else:
        assert response.json()["data"] == {"ready": True}
        expert.recover_caller_instance.assert_awaited_once_with(user_id=HUMAN, bot_id=BOT, owner_id=OWNER, poll=False, iam_token=None)
        expert.observe_conversation_caller.assert_not_awaited()


@pytest.mark.parametrize("method,path", [("GET", STATUS), ("POST", RESTART)])
@pytest.mark.parametrize("unavailable", [False, True])
def test_friendship_denial_or_unavailability_never_reaches_runtime(recovery_client, method, path, unavailable):
    client, relay, friendships, expert = recovery_client
    relay.resolve_bot_off_loop.side_effect = ManagedBotNotFoundError("not an operator")
    if unavailable:
        friendships.is_friend.side_effect = FriendshipSourceUnavailableError("sentinel provider detail")
    else:
        friendships.is_friend.return_value = False
    response = request(client, method, path)
    assert response.status_code == (502 if unavailable else 404), response.text
    assert "sentinel provider detail" not in response.text
    expert.observe_conversation_caller.assert_not_awaited()
    expert.recover_caller_instance.assert_not_awaited()


@pytest.mark.parametrize("call_type,independent,engine", [
    ("owner", True, "openclaw"),
    ("caller", False, "teclaw"),
])
@pytest.mark.parametrize("method,path", [("GET", STATUS), ("POST", RESTART)])
def test_shared_runtime_is_refused_before_service_call(recovery_client, call_type, independent, engine, method, path):
    client, relay, friendships, expert = recovery_client
    relay.resolve_bot_off_loop.return_value = BotFacts(
        bot_id=BOT, owner_id=OWNER, bot_type="service", active_engine=engine,
        call_type=call_type, requires_caller_chat_instance=independent,
    )
    response = request(client, method, path)
    assert response.status_code == 404, response.text
    friendships.is_friend.assert_not_called()
    expert.observe_conversation_caller.assert_not_awaited()
    expert.recover_caller_instance.assert_not_awaited()


@pytest.mark.parametrize("failure,status", [
    (BotNotFoundError, 404),
    (BotNotActiveError, 404),
    (BotNotPublishedError, 404),
    (ChatPermissionError, 404),
    (ChatConnectionError, 502),
    (BaasServiceError, 502),
])
def test_recovery_errors_are_mapped_without_leaking_provider_details(recovery_client, failure, status):
    client, _, friendships, expert = recovery_client
    expert.recover_caller_instance.side_effect = failure("sentinel provider detail")
    response = request(client, "POST", RESTART)
    assert response.status_code == status, response.text
    assert "sentinel provider detail" not in response.text
    friendships.is_friend.assert_not_called()


@pytest.mark.parametrize("failure,status", [(BotNotFoundError, 404), (BaasServiceError, 502)])
def test_observation_errors_are_mapped_without_leaking_provider_details(recovery_client, failure, status):
    client, _, friendships, expert = recovery_client
    expert.observe_conversation_caller.side_effect = failure("sentinel provider detail")
    response = request(client, "GET", STATUS)
    assert response.status_code == status, response.text
    assert "sentinel provider detail" not in response.text
    friendships.is_friend.assert_not_called()


@pytest.mark.parametrize("poll", [False, True])
def test_recovery_forwards_authenticated_iam_cookie(recovery_client, poll):
    client, _, _, expert = recovery_client
    client.cookies.set("IAM_TOKEN", "caller-credential")
    response = request(client, "POST", RESTART, poll=poll)
    assert response.status_code == 200
    expert.recover_caller_instance.assert_awaited_once_with(
        user_id=HUMAN, bot_id=BOT, owner_id=OWNER, poll=poll,
        iam_token=client.cookies.get("IAM_TOKEN"),
    )


def test_busy_restart_is_conflict_and_not_accepted(recovery_client):
    client, _, _, expert = recovery_client
    expert.recover_caller_instance.side_effect = CallerLifecycleBusyError("internal lock detail")
    response = request(client, "POST", RESTART)
    assert response.status_code == 409
    assert "internal lock detail" not in response.text
