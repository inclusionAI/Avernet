"""Endpoint coverage for the user-level Bot pin contract."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.openapi_v1.bot_pins.router import router
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.principal import USER_ID_QUERY
from agentclaw.community.api.bot_pin_service import BotPinServiceProtocol
from agentclaw.community.core.bot_pins.errors import BotPinLimitExceededError
from agentclaw.community.core.bot_pins.models import BotPinRecord
from agentclaw.community.core.repository.protocols.bot import BotRepository


class _Bots:
    def get_by_id_and_owner(self, bot_id: str, owner_id: str):
        if bot_id in {"missing", "foreign"}:
            return None
        return {"bot_id": bot_id, "owner_id": owner_id}

    def get_by_id(self, bot_id: str):
        return {"bot_id": bot_id} if bot_id != "missing" else None


class _Pins:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], list[str]] = {}

    def list_pins(self, *, user_id: str, scope: str):
        return [
            BotPinRecord(
                id=index + 1,
                user_id=user_id,
                scope=scope,
                bot_id=bot_id,
                sort_order=index,
                env="dev",
            )
            for index, bot_id in enumerate(self.rows.get((user_id, scope), []))
        ]

    def set_pin(self, *, user_id: str, scope: str, bot_id: str, pinned: bool):
        bots = self.rows.setdefault((user_id, scope), [])
        if not pinned:
            if bot_id in bots:
                bots.remove(bot_id)
            return None
        if bot_id in bots:
            return BotPinRecord(
                id=1,
                user_id=user_id,
                scope=scope,
                bot_id=bot_id,
                sort_order=bots.index(bot_id),
                env="dev",
            )
        if len(bots) >= 5:
            raise BotPinLimitExceededError(scope, 5)
        bots.append(bot_id)
        return BotPinRecord(
            id=len(bots),
            user_id=user_id,
            scope=scope,
            bot_id=bot_id,
            sort_order=len(bots),
            env="dev",
        )


def _client(pins: _Pins) -> TestClient:
    class _M(Module):
        def configure(self, binder):
            binder.bind(BotPinServiceProtocol, to=pins)
            binder.bind(BotRepository, to=_Bots())

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": "u1"}
    attach_injector(app, Injector([_M()]))
    return TestClient(app)


def _call(client: TestClient, method: str, path: str, **kwargs):
    kwargs.setdefault("params", {})
    kwargs["params"] = {USER_ID_QUERY: "u1", **kwargs["params"]}
    return client.request(method, path, **kwargs)


def test_list_returns_the_independent_pin_list():
    pins = _Pins()
    pins.rows[("u1", "conversation:managed")] = ["b2", "b1"]
    response = _call(
        _client(pins),
        "GET",
        "/openapi/v1/bots/pins",
        params={"scope": "conversation:managed"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 200000
    assert body["data"]["max_pins"] == 5
    assert [item["bot_id"] for item in body["data"]["items"]] == ["b2", "b1"]


def test_pin_and_unpin_return_the_resulting_state():
    pins = _Pins()
    client = _client(pins)

    pinned = _call(
        client,
        "PUT",
        "/openapi/v1/bots/pins/b1",
        json={"scope": "space:12", "pinned": True},
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["data"] == {
        "bot_id": "b1",
        "scope": "space:12",
        "pinned": True,
        "sort_order": 1,
    }

    unpinned = _call(
        client,
        "PUT",
        "/openapi/v1/bots/pins/b1",
        json={"scope": "space:12", "pinned": False},
    )
    assert unpinned.status_code == 200, unpinned.text
    assert unpinned.json()["data"]["pinned"] is False


def test_sixth_pin_is_rejected():
    pins = _Pins()
    pins.rows[("u1", "space:12")] = ["b1", "b2", "b3", "b4", "b5"]
    response = _call(
        _client(pins),
        "PUT",
        "/openapi/v1/bots/pins/b6",
        json={"scope": "space:12", "pinned": True},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == 409000


def test_missing_bot_is_not_found():
    response = _call(
        _client(_Pins()),
        "PUT",
        "/openapi/v1/bots/pins/missing",
        json={"scope": "space:12", "pinned": True},
    )
    assert response.status_code == 404, response.text


def test_unknown_scope_is_rejected():
    response = _call(
        _client(_Pins()),
        "GET",
        "/openapi/v1/bots/pins",
        params={"scope": "other:x"},
    )
    assert response.status_code == 400, response.text


def test_managed_list_rejects_a_bot_the_caller_does_not_own():
    response = _call(
        _client(_Pins()),
        "PUT",
        "/openapi/v1/bots/pins/foreign",
        json={"scope": "conversation:managed", "pinned": True},
    )
    assert response.status_code == 404, response.text


def test_lists_are_isolated_per_user():
    pins = _Pins()
    pins.rows[("u2", "conversation:managed")] = ["other-user-bot"]
    response = _call(
        _client(pins),
        "GET",
        "/openapi/v1/bots/pins",
        params={"scope": "conversation:managed"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["items"] == []


def test_unpin_works_for_a_bot_that_no_longer_exists_and_get_self_heals():
    pins = _Pins()
    pins.rows[("u1", "space:12")] = ["missing"]
    client = _client(pins)

    unpinned = _call(
        client,
        "PUT",
        "/openapi/v1/bots/pins/missing",
        json={"scope": "space:12", "pinned": False},
    )
    assert unpinned.status_code == 200, unpinned.text
    assert pins.rows[("u1", "space:12")] == []

    pins.rows[("u1", "space:12")] = ["missing"]
    listed = _call(
        client,
        "GET",
        "/openapi/v1/bots/pins",
        params={"scope": "space:12"},
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"]["items"] == []
    assert pins.rows[("u1", "space:12")] == []
