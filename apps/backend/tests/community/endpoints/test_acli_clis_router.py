"""Endpoint coverage for ``/openapi/v1/bots/{bot_id}/clis``.

The cases run the real router, service, task queue, Passport scope writer and
engine port. The bot's container is the in-memory adapter's simulated acli
install target, reached through a fake device resolver; Passport is the test
profile's recording fake. The market search reaches the test profile's stubbed
HTTP client at a configured URL. The test world runs no task worker, so writes
are asked for ``async`` and answered with the operation they enqueued; running
operations to their end is pinned by the service tests in
``tests/community/core/acli_clis``.
"""

from __future__ import annotations

import time
from typing import Annotated

import httpx

import jwt
import pytest

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.core.repository.implementations.skill_center.cli_delivery_model import BotCliDelivery
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.di import config as cfg
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.http_client import QUALIFIER_GENERAL, HttpClient
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)
from tests.community.endpoints.acli_seeds import seed_running_operation
from tests.community.framework.device_seams import install_fake_resolver


_OWNER_ID = "acli_clis_owner"
_BOT_ID = "acli_clis_bot"
_PRINCIPAL_KEY = "acli-clis-openapi-signing-key-0032b"


class _Secret:
    secret_user = "test"
    secret_value = _PRINCIPAL_KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal() -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 3600,
            "principals": [
                {
                    "type": "user",
                    "subject": {"id": _OWNER_ID, "username": "acli@example.test"},
                }
            ],
        },
        _PRINCIPAL_KEY,
        algorithm="HS256",
    )


_HEADERS = {PRINCIPAL_HEADER: _principal()}
_QUERY = {"user_id": _OWNER_ID}


def _seed_owner(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    make_staff_user(world, user_id=_OWNER_ID)


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/availability",
    scenario="happy",
    input=CaseInput(headers=_HEADERS),
    seed=_seed_owner,
    expect=ExpectSuccess(status=200, json_contains={"code": 200000, "data": {"visible": True}}),
)
def market_cli_availability_happy():
    """The literal availability path returns the community default."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/availability",
    scenario="unauthenticated",
    input=CaseInput(),
    seed=_seed_owner,
    expect=ExpectError(status=401, json_contains={"code": 401000}),
)
def market_cli_availability_unauthenticated():
    """The availability probe requires a verified principal."""


def _seed_market_cli_disabled(world) -> None:
    _seed_owner(world)
    world.injector.binder.bind(cfg.ManagedCliConfig, to=cfg.ManagedCliConfig(
        enabled=False, user_whitelist=["another-user"],
    ))


def _seed_market_cli_whitelisted(world) -> None:
    _seed_owner(world)
    world.injector.binder.bind(cfg.ManagedCliConfig, to=cfg.ManagedCliConfig(
        enabled=False, user_whitelist=[_OWNER_ID],
    ))


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/availability",
    scenario="disabled",
    input=CaseInput(headers=_HEADERS, query_params={"user_id": "another-user"}),
    seed=_seed_market_cli_disabled,
    expect=ExpectSuccess(status=200, json_contains={"data": {"visible": False}}),
)
def market_cli_availability_disabled():
    """A query parameter cannot impersonate a whitelisted user."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/availability",
    scenario="whitelisted",
    input=CaseInput(headers=_HEADERS),
    seed=_seed_market_cli_whitelisted,
    expect=ExpectSuccess(status=200, json_contains={"data": {"visible": True}}),
)
def market_cli_availability_whitelisted():
    """The caller's verified identity can override the deployment default."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis",
    scenario="disabled",
    input=CaseInput(headers=_HEADERS, query_params={"user_id": "another-user"}),
    seed=_seed_market_cli_disabled,
    expect=ExpectError(status=403, json_contains={"code": 403000, "message": "Forbidden", "data": None}),
)
def market_cli_list_disabled():
    """The catalog uses the same verified identity as its availability probe."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="disabled",
    input=CaseInput(headers=_HEADERS, path_params={"cli_code": "example-cli"}),
    seed=_seed_market_cli_disabled,
    expect=ExpectError(status=403, json_contains={"code": 403000}),
)
def market_cli_detail_disabled():
    """Availability is checked before calling the catalog service."""


def _seed_bot(world, *, clis: list[str] | None = None) -> dict:
    """An active openclaw service bot with a running container and these grants."""
    _seed_owner(world)
    bot = make_bot(
        world,
        bot_id=_BOT_ID,
        owner_id=_OWNER_ID,
        bot_type="service",
        status="ACTIVE",
        active_engine="openclaw",
    )
    world.get(PassportPlugin).set_response(
        "query_agent_passport",
        {
            "mcps": [],
            "clis": [
                {"cli_code": code, "cli_name": code, "cli_desc": "", "identity_mode": "owner"}
                for code in (clis if clis is not None else ["dataphin"])
            ],
        },
    )
    install_fake_resolver(world)
    return bot


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "clis", None),
    ("POST", "clis", {"cli_code": "example-cli"}),
    ("DELETE", "clis/example-cli", None),
    ("POST", "clis/example-cli/retry", None),
    ("GET", "skill-sets/1/clis", None),
    ("PUT", "skill-sets/1/clis/example-cli", None),
    ("DELETE", "skill-sets/1/clis/example-cli", None),
])
async def test_bot_market_cli_routes_are_disabled(world, async_client, method, path, body):
    _seed_bot(world)
    world.injector.binder.bind(cfg.ManagedCliConfig, to=cfg.ManagedCliConfig(enabled=False))
    response = await async_client.request(
        method, f"/openapi/v1/bots/{_BOT_ID}/{path}", headers=_HEADERS,
        params=_QUERY | {"async": "true"}, json=body,
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == 403000, response.text


@pytest.mark.asyncio
async def test_market_cli_disabled_does_not_disable_skill_set_reads(world, async_client):
    _seed_bot(world)
    world.injector.binder.bind(cfg.ManagedCliConfig, to=cfg.ManagedCliConfig(enabled=False))
    response = await async_client.get(
        f"/openapi/v1/bots/{_BOT_ID}/skill-sets", headers=_HEADERS, params=_QUERY,
    )
    assert response.status_code == 200, response.text


def _seed_bot_with_added_cli(world) -> None:
    _seed_bot(world, clis=["dataphin", "yuque-cli"])


def _seed_verify_bot_with_added_cli(world) -> None:
    bot = _seed_bot_with_stateful_passport(world, ("dataphin", "yuque-cli"))
    world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"],
        "source_bot_id": _BOT_ID,
        "publish_bot_id": _BOT_ID,
        "name": bot["bot_name"],
        "owner_id": _OWNER_ID,
        "permission_owner": _OWNER_ID,
        "env": get_current_env(),
        "status": PublishStatus.VALIDATING.value,
        "ext": {"binding": {"verify": 1000}},
    })


def _seed_bot_with_stateful_passport(world, codes: tuple[str, ...] = ("dataphin",)) -> dict:
    """Passport keeps what is written, so a write's read-back sees its effect."""
    bot = _seed_bot(world)
    passport = world.get(PassportPlugin)
    clis = [{"cli_code": code, "cli_name": code, "cli_desc": "", "identity_mode": "owner"}
            for code in codes]

    def update_cli_identity(*, cli_items, **_kwargs):
        clis[:] = [dict(item) for item in cli_items]

    passport.set_override("update_cli_identity_to_agent_principal", update_cli_identity)
    passport.set_override(
        "query_agent_passport", lambda *_a, **_k: {"mcps": [], "clis": list(clis)}
    )
    return bot


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/clis",
    scenario="happy",
    input=CaseInput(path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS),
    seed=_seed_bot_with_added_cli,
    expect=ExpectSuccess(status=200, json_contains={"code": 200000}),
    extra_assertions=(lambda response, _world: _assert_default_listed(response, "dataphin"),),
)
def list_bot_clis_happy():
    """The container's tools plus the bot's defaults, flagged."""


def _assert_default_listed(response, code: str) -> None:
    items = {item["cli_code"]: item for item in response.json()["data"]}
    assert items[code] == {
        "cli_code": code, "cli_name": code, "cli_desc": "", "identity_mode": "owner",
        "default": True, "desired": True, "installed": False, "legacy_runtime": False,
        "delivery_status": None, "last_error": None, "last_operation_id": None,
    }, response.json()


def _seed_personal_bot(world) -> None:
    _seed_owner(world)
    make_bot(world, bot_id=_BOT_ID, owner_id=_OWNER_ID, bot_type="personal",
             status="ACTIVE", active_engine="openclaw")
    install_fake_resolver(world)


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/clis",
    scenario="stage_on_personal_bot",
    input=CaseInput(path_params={"bot_id": _BOT_ID}, query_params=_QUERY | {"stage": "draft"},
                    headers=_HEADERS),
    seed=_seed_personal_bot,
    expect=ExpectError(status=422, json_contains={"message": "Only service bots take a stage"}),
)
def list_bot_clis_stage_on_personal_bot():
    """A personal bot has one runtime; naming a stage for it is refused."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/clis",
    scenario="error",
    input=CaseInput(path_params={"bot_id": "missing_acli_bot"}, query_params=_QUERY, headers=_HEADERS),
    seed=_seed_owner,
    expect=ExpectError(status=404, json_contains={"message": "Not found", "data": None}),
)
def list_bot_clis_missing_bot():
    """An absent bot reads as the standard 404."""


_MARKET_URL = "https://market.example.test/api/v1/cli-tools/search"


def _seed_market(world) -> None:
    """A configured market whose API answers with two published tools."""
    _seed_owner(world)
    world.injector.binder.bind(
        cfg.AcliMarketConfig, to=cfg.AcliMarketConfig(search_url=_MARKET_URL), scope=None
    )
    world.get(Annotated[HttpClient, QUALIFIER_GENERAL]).set_response(
        "get",
        httpx.Response(
            200,
            json={"success": True, "errorMsg": None, "data": [
                {"id": 1, "name": "deepinsight-cli", "command": "di",
                 "description": "1", "version": "1.0.9", "readme": "# DI"},
                {"id": 2, "name": "dataphin", "command": "dataphin",
                 "description": "dataphinCLI工具", "version": "1.4.14"},
            ]},
            request=httpx.Request("GET", _MARKET_URL),
        ),
    )


def _seed_bot_and_market(world) -> None:
    _seed_market(world)
    _seed_bot(world)


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis",
    scenario="happy",
    input=CaseInput(query_params={"keyword": "d", "page_size": 1}, headers=_HEADERS),
    seed=_seed_market,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "items": [{"name": "deepinsight-cli", "command": "di",
                           "description": "1", "version": "1.0.9"}],
                "total": 2,
                "has_more": True,
            },
        },
    ),
)
def search_acli_market_happy():
    """The backend asks the configured market API; no bot or container is involved."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis",
    scenario="empty_catalog",
    input=CaseInput(query_params={"keyword": "d"}, headers=_HEADERS),
    seed=_seed_owner,
    expect=ExpectSuccess(
        status=200, json_contains={"data": {"items": [], "total": 0, "has_more": False}},
    ),
)
def search_acli_market_empty():
    """A deployment with no catalog source returns an empty page."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/clis",
    scenario="happy",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_QUERY | {"async": "true"},
        headers=_HEADERS,
        json_body={"cli_code": "example-cli"},
    ),
    seed=_seed_bot_with_stateful_passport,
    expect=ExpectSuccess(
        status=202,
        json_contains={
            "data": {"kind": "operation", "action": "install", "cli_code": "example-cli",
                     "stage": "draft", "status": "running", "step": "granting"},
        },
    ),
)
def add_bot_cli_happy():
    """Enqueued: the operation answers at once, about to grant and then install."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/clis/{cli_code}/install/cancel",
    scenario="error",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "cli_code": "deepinsight-cli"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_bot,
    expect=ExpectError(status=409, json_contains={"message": "No such CLI operation is running"}),
)
def cancel_bot_cli_install_not_active():
    """Nothing is running to cancel."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/cli-operations",
    scenario="happy",
    input=CaseInput(path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS),
    seed=_seed_bot,
    expect=ExpectSuccess(status=200, json_contains={"code": 200000, "data": None}),
)
def list_cli_operations_happy():
    """No add or remove is running in the runtime."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/cli-operations/{operation_id}",
    scenario="error",
    input=CaseInput(path_params={"bot_id": _BOT_ID, "operation_id": "0" * 32},
                    query_params=_QUERY, headers=_HEADERS),
    seed=_seed_bot,
    expect=ExpectError(status=404, json_contains={"message": "Not found", "data": None}),
)
def get_cli_operation_unknown():
    """An operation id this bot never had reads as the standard 404."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/clis",
    scenario="error",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"cli_code": "di"},
    ),
    seed=_seed_bot_and_market,
    expect=ExpectError(
        status=422,
        json_contains={
            "message": "Use the tool's acli market name",
            "data": {"market_name": "deepinsight-cli"},
        },
    ),
)
def add_bot_cli_alias():
    """A command alias is refused with the market name to use instead."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/clis/{cli_code}",
    scenario="happy",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "cli_code": "yuque-cli"},
        query_params=_QUERY | {"async": "true", "stage": "verify"},
        headers=_HEADERS,
    ),
    seed=_seed_verify_bot_with_added_cli,
    expect=ExpectSuccess(
        status=202,
        json_contains={"data": {"action": "uninstall", "cli_code": "yuque-cli",
                                "stage": "verify", "status": "running"}},
    ),
)
def remove_bot_cli_happy():
    """Enqueued for the verify runtime; the grant is never revoked."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/clis/{cli_code}",
    scenario="error",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "cli_code": "dataphin"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_bot,
    expect=ExpectError(
        status=409, json_contains={"code": 409210, "data": None}
    ),
)
def remove_default_bot_cli():
    """A default CLI is re-granted at every start, so removing it is refused."""


_RUNNING_ID = "1" * 32


def _seed_running_install(world) -> None:
    bot = _seed_bot(world)
    seed_running_operation(world, bot=bot, action="install", cli_code="yuque-cli",
                           operation_id=_RUNNING_ID)


def _seed_running_uninstall(world) -> None:
    bot = _seed_bot(world)
    seed_running_operation(world, bot=bot, action="uninstall", cli_code="yuque-cli")


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/cli-operations/{operation_id}",
    scenario="happy",
    input=CaseInput(path_params={"bot_id": _BOT_ID, "operation_id": _RUNNING_ID},
                    query_params=_QUERY, headers=_HEADERS),
    seed=_seed_running_install,
    expect=ExpectSuccess(status=200, json_contains={"data": {
        "operation_id": _RUNNING_ID, "action": "install", "status": "running",
        "step": "installing",
    }}),
)
def get_cli_operation_happy():
    """A running install reads back by its id."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/cli-operations",
    scenario="error",
    input=CaseInput(path_params={"bot_id": _BOT_ID}, query_params=_QUERY | {"stage": "online"},
                    headers=_HEADERS),
    seed=_seed_personal_bot,
    expect=ExpectError(status=422, json_contains={"message": "Only service bots take a stage"}),
)
def list_cli_operations_stage_on_personal_bot():
    """A personal bot has one runtime."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/clis/{cli_code}/install/cancel",
    scenario="happy",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "cli_code": "yuque-cli"},
        query_params=_QUERY | {"async": "true"},
        headers=_HEADERS,
    ),
    seed=_seed_running_install,
    expect=ExpectSuccess(status=202, json_contains={"data": {
        "kind": "cancel", "action": "install", "cli_code": "yuque-cli", "status": "running",
    }}),
)
def cancel_bot_cli_install_happy():
    """A running install's cancel is enqueued and answered at once."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/clis/{cli_code}/uninstall/cancel",
    scenario="happy",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "cli_code": "yuque-cli"},
        query_params=_QUERY | {"async": "true"},
        headers=_HEADERS,
    ),
    seed=_seed_running_uninstall,
    expect=ExpectSuccess(status=202, json_contains={"data": {
        "kind": "cancel", "action": "uninstall", "status": "running",
    }}),
)
def cancel_bot_cli_uninstall_happy():
    """A running uninstall's cancel is enqueued and answered at once."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/clis/{cli_code}/uninstall/cancel",
    scenario="error",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "cli_code": "yuque-cli"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_running_install,
    expect=ExpectError(status=409, json_contains={"message": "No such CLI operation is running"}),
)
def cancel_bot_cli_uninstall_not_active():
    """The running operation is an install, so there is no uninstall to cancel."""



def _seed_cli_catalog(world) -> None:
    from agentclaw.community.plugin_api.cli_center import CLICenterPlugin
    from agentclaw.community.plugins.community.cli_center import CommunityCLICenter

    _seed_owner(world)
    world.injector.binder.bind(
        CLICenterPlugin,
        to=CommunityCLICenter(registry=[
            {"name": "scan-cli", "description": "Build scan", "category": "build"},
            {"package_name": "@example/inspect-cli", "name": "Inspect", "command": "inspect",
             "description": "Build inspector", "version": "1.0", "category": "build",
             "author": "Example", "status": "published", "is_public": True,
             "readme": "# Inspect", "released_at": "2026-12-01T00:00:00Z"},
            {"name": "lint-cli", "description": "Checks style", "category": "build"},
            {"name": "logs-cli", "description": "Build logs", "category": "ops"},
            {"name": "draft-cli", "description": "Build draft", "category": "build",
             "status": "draft"},
            {"name": "private-cli", "description": "Build private", "category": "build",
             "is_public": False},
        ]),
        scope=None,
    )


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis",
    scenario="catalog_filters",
    input=CaseInput(
        query_params={"keyword": "build", "category": "build", "sort_by": "name",
                      "page_no": 1, "page_size": 1},
        headers=_HEADERS,
    ),
    seed=_seed_cli_catalog,
    expect=ExpectSuccess(status=200, json_contains={"data": {
        "items": [{"cli_code": "inspect-cli", "package_name": "@example/inspect-cli",
                   "name": "Inspect", "command": "inspect", "description": "Build inspector",
                   "version": "1.0", "category": "build", "author": "Example",
                   "is_public": True}],
        "total": 2,
        "has_more": True,
    }}),
)
def search_cli_catalog_filters():
    """Search uses visible totals, preserves package metadata and returns a bare CLI code."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="happy",
    input=CaseInput(path_params={"cli_code": "inspect-cli"}, headers=_HEADERS),
    seed=_seed_cli_catalog,
    expect=ExpectSuccess(status=200, json_contains={"data": {
        "cli_code": "inspect-cli", "package_name": "@example/inspect-cli",
        "name": "Inspect", "command": "inspect", "description": "Build inspector",
        "version": "1.0", "category": "build", "author": "Example",
        "is_public": True, "readme": "# Inspect", "released_at": "2026-12-01T00:00:00Z",
    }}),
)
def get_cli_catalog_detail():
    """A canonical code resolves details without a bot."""


def _seed_whitelisted_cli_catalog(world) -> None:
    _seed_cli_catalog(world)
    _seed_market_cli_whitelisted(world)


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="whitelisted",
    input=CaseInput(path_params={"cli_code": "inspect-cli"}, headers=_HEADERS),
    seed=_seed_whitelisted_cli_catalog,
    expect=ExpectSuccess(status=200, json_contains={"data": {"cli_code": "inspect-cli"}}),
)
def get_cli_catalog_whitelisted():
    """A whitelisted user can use the actual catalog while the switch is off."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="error",
    input=CaseInput(path_params={"cli_code": "missing-cli"}, headers=_HEADERS),
    seed=_seed_cli_catalog,
    expect=ExpectError(status=404, json_contains={"message": "Not found", "data": None}),
)
def get_cli_catalog_missing():
    """An unknown code returns an enveloped 404."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="invalid_code",
    input=CaseInput(path_params={"cli_code": "@inspect-cli"}, headers=_HEADERS),
    seed=_seed_cli_catalog,
    expect=ExpectError(status=422),
)
def get_cli_catalog_invalid_code():
    """Reject invalid CLI identifiers at the HTTP boundary."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis",
    scenario="catalog_second_page",
    input=CaseInput(
        query_params={"keyword": "build", "category": "build", "sort_by": "name",
                      "page_no": 2, "page_size": 1},
        headers=_HEADERS,
    ),
    seed=_seed_cli_catalog,
    expect=ExpectSuccess(status=200, json_contains={"data": {
        "items": [{"cli_code": "scan-cli"}], "total": 2, "has_more": False,
    }}),
)
def search_cli_catalog_second_page():
    """Filters and ordering are applied before the second page is selected."""


def _seed_unavailable_cli_catalog(world) -> None:
    from agentclaw.community.plugin_api.cli_center import CLICenterPlugin

    _seed_owner(world)

    def fail(*_args, **_kwargs):
        raise TimeoutError("upstream connection timed out")

    center = world.get(CLICenterPlugin)
    center.set_override("get_cli_list", fail)
    center.set_override("get_cli_detail_by_code", fail)


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis",
    scenario="error",
    input=CaseInput(headers=_HEADERS),
    seed=_seed_unavailable_cli_catalog,
    expect=ExpectError(
        status=502, json_contains={"message": "The acli market is unavailable", "data": None},
    ),
)
def search_cli_catalog_unavailable():
    """A catalog outage returns a sanitized upstream error."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="catalog_unavailable",
    input=CaseInput(path_params={"cli_code": "inspect-cli"}, headers=_HEADERS),
    seed=_seed_unavailable_cli_catalog,
    expect=ExpectError(
        status=502, json_contains={"message": "The acli market is unavailable", "data": None},
    ),
)
def get_cli_catalog_unavailable():
    """A catalog outage is distinguishable from missing detail."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/market/clis/{cli_code}",
    scenario="catalog_unauthenticated",
    input=CaseInput(path_params={"cli_code": "inspect-cli"}),
    seed=_seed_cli_catalog,
    expect=ExpectError(status=401),
)
def get_cli_catalog_requires_authentication():
    """The tenant-wide catalog still requires a verified principal."""


_RETRY = "/openapi/v1/bots/{bot_id}/clis/{cli_code}/retry"
_RETRY_INPUT = CaseInput(
    path_params={"bot_id": _BOT_ID, "cli_code": "retry-cli"},
    query_params=_QUERY,
    headers=_HEADERS,
)
_FAILED_OPERATION_ID = "f" * 32


def _seed_failed_cli_delivery(world) -> None:
    bot = _seed_bot(world)
    with world.get(DatabasePlugin).transactional_orm_session() as session:
        session.add(BotCliDelivery(
            env=get_current_env(), bot_pk=bot["id"], stage="draft", cli_code="retry-cli",
            desired_action="install", status="failed", last_operation_id=_FAILED_OPERATION_ID,
            last_error="The install failed",
        ))


def _assert_fresh_retry(response, _world):
    assert response.json()["data"]["operation_id"] != _FAILED_OPERATION_ID


@endpoint_test(
    method="POST", path=_RETRY, scenario="happy", input=_RETRY_INPUT,
    seed=_seed_failed_cli_delivery,
    expect=ExpectSuccess(status=202, json_contains={"data": {
        "cli_code": "retry-cli", "stage": "draft", "action": "install", "status": "running",
    }}),
    extra_assertions=(_assert_fresh_retry,),
)
def retry_failed_cli_delivery():
    """A failed managed install is accepted as a new operation."""


@endpoint_test(
    method="POST", path=_RETRY, scenario="error", input=_RETRY_INPUT, seed=_seed_bot,
    expect=ExpectError(status=409, json_contains={"code": 409212}),
)
def retry_cli_without_failed_delivery():
    """Retry requires a failed or cancelled delivery."""
