"""BCN Bot handlers retain resolved Owner, public guards and legacy form rules."""

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Request
from pydantic import ValidationError

from agentclaw.community.adapters.http.openapi_v1.authorization import (
    AUTHORIZATION,
    Check,
    EDIT_LOCK,
)
from agentclaw.community.adapters.http.openapi_v1.channels.bcn_router import (
    BcnBindingCreate,
    list_bcn_bindings,
    create_bcn_binding,
    delete_bcn_binding,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.channel.bcn_channel_service_protocol import (
    BcnBinding,
    BcnBindings,
)
from agentclaw.community.core.channel.services.bcn_channel_service import (
    BcnChannelService,
)
from agentclaw.community.core.engine_runtime.models import BotFacts


class Relay:
    async def resolve_bot_off_loop(self, bot_id, owner_id, caller_id):
        assert caller_id == "collaborator"
        return BotFacts(
            bot_id=bot_id,
            bot_type="service",
            active_engine="openclaw",
            owner_id="real-owner",
        )


class Service:
    def __init__(self):
        self.calls = []

    def list_bindings(self, bot, owner, headers):
        self.calls.append((bot, owner, headers))
        return BcnBindings([], "bot:entity", "")

    def create_binding(self, bot, owner, config, headers):
        self.calls.append((bot, owner, headers))
        assert config["final_display"] == "final_only"
        return BcnBinding("binding", "bot:entity", "robot", "pre", "active", {})

    def delete_binding(self, bot, owner, binding_id, headers):
        self.calls.append((bot, owner, headers))
        assert binding_id == "binding"


@pytest.mark.asyncio
async def test_collaborator_operations_use_resolved_owner_and_current_headers():
    service = Service()
    request = Request(
        {
            "type": "http",
            "headers": [(b"cookie", b"fixture")],
            "path": "/",
            "query_string": b"",
        }
    )
    args = dict(
        bot_id="bot",
        owner_id="entity",
        user_id="collaborator",
        request=request,
        relay=Relay(),
        service=service,
    )
    await list_bcn_bindings(**args)
    body = BcnBindingCreate(
        robot_code="robot",
        client_id="app",
        client_secret="dummy",
        final_display="final_only",
    )
    await create_bcn_binding(body=body, **args)
    await delete_bcn_binding(binding_id="binding", **args)
    assert service.calls == [("bot", "real-owner", {"cookie": "fixture"})] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [
        {"type": "bot", "id": "original:entity", "name": "研发助手"},
        {"type": "group", "id": "grp_7", "name": "研发协作群"},
        {"type": "group", "id": "grp_8", "name": None},
        None,
    ],
)
async def test_create_conflict_only_projects_visible_target(target):
    params = {"reason": "private reason"}
    if target:
        params["conflicting_target"] = {**target, "config": {"client_secret": "dummy"}}

    def post(path, **kwargs):
        assert path == "/channels/bindings"
        assert kwargs["headers"] == {"cookie": "fixture"}
        return httpx.Response(409, json={"code": "conflict", "params": params})

    service = BcnChannelService(
        SimpleNamespace(post=post),
        SimpleNamespace(get_bot_by_address=lambda *_: {"entity_id": "entity"}),
        Service(),
        "",
    )
    response = await create_bcn_binding(
        bot_id="new-bot",
        owner_id="entity",
        user_id="collaborator",
        request=Request({"type": "http", "headers": [(b"cookie", b"fixture")]}),
        body=BcnBindingCreate(
            robot_code="robot", client_id="app", client_secret="dummy"
        ),
        relay=Relay(),
        service=service,
    )
    assert response.status_code == 409
    expected = {"error_code": "channel_binding_conflict", "conflicting_target": target}
    assert json.loads(response.body) == {
        "code": 409000,
        "message": "Channel binding conflict",
        "data": expected if target else None,
        "request_id": "",
    }


def test_public_read_write_guards_are_explicit():
    base = "/openapi/v1/bots/{bot_id}/channels/bcn-bindings"
    assert AUTHORIZATION[("GET", base)] == Check(PermissionLevel.MEMBER)
    assert AUTHORIZATION[("POST", base)] == Check(PermissionLevel.ADMIN, EDIT_LOCK)
    assert AUTHORIZATION[("DELETE", base + "/{binding_id}")] == Check(
        PermissionLevel.ADMIN, EDIT_LOCK
    )


def test_streaming_requires_card_and_rejects_caller_supplied_target_or_env():
    values = dict(robot_code="robot", client_id="app", client_secret="dummy")
    for extra in (
        {"enable_streaming_cards": True},
        {"env": "prod"},
        {"target_id": "foreign"},
    ):
        with pytest.raises(ValidationError):
            BcnBindingCreate(**values, **extra)
