"""Endpoint-framework coverage for Bot Workshop Channels and Space assignment."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Annotated

import httpx
import jwt

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.channel_service import ChannelServiceProtocol
from agentclaw.community.api.space_service import SpaceServiceProtocol
from agentclaw.community.core.channel.models import ChannelRecord
from agentclaw.community.plugin_api.http_client import HttpClient, QUALIFIER_BCN
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.factories.bot_collaborator import (
    make_bot,
    make_collaborator_record,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_overrides,
    endpoint_test,
)

_OWNER = "bot-workshop-channel-owner"
_BOT = "bot-workshop-channel-bot"
_KEY = "bot-workshop-channel-signing-key-at-least-32-bytes"
_CHANNEL_ID = 1


class _Secret:
    secret_user = "test"
    secret_value = _KEY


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
                    "subject": {
                        "id": _OWNER,
                        "username": "bot-workshop-channel@example.test",
                    },
                }
            ],
        },
        _KEY,
        algorithm="HS256",
    )


_HEADERS = {PRINCIPAL_HEADER: _principal()}
_QUERY = {"user_id": _OWNER}
_CREATE_BODY = {
    "type": "dingding",
    "description": "Endpoint Channel",
    "config": {"client_id": "client-1", "client_secret": "secret-1"},
}


def _seed_real_bcn_channels(world, *, owner_id: str = _OWNER) -> dict:
    _boot_verifier()
    bot = make_bot(
        world, bot_id=_BOT, owner_id=owner_id, bot_type="personal", status="ACTIVE"
    )
    binding = {
        "id": "legacy-bcn-binding",
        "channel_type": "dingtalk",
        "account_ref": "robot-code",
        "target": {"bot": {"bot_id": f"{_BOT}:{owner_id}"}},
        "env": "test",
        "status": "active",
        "config": {
            "robot_code": "robot-code",
            "client_id": "app-key",
            "final_display": "final_only",
        },
    }
    boundary = world.get(Annotated[HttpClient, QUALIFIER_BCN])
    boundary.set_response("get", httpx.Response(200, json={"items": [binding]}))
    boundary.set_response("post", httpx.Response(200, json=binding))
    boundary.set_response("delete", httpx.Response(200, json={"ok": True}))
    return bot


def _seed_member_bcn_channels(world) -> None:
    bot = _seed_real_bcn_channels(world, owner_id="resource-owner")
    make_collaborator_record(
        world,
        bot_pk=bot["id"],
        bot_id=_BOT,
        owner_id="resource-owner",
        user_id=_OWNER,
        role="member",
    )


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings",
    scenario="legacy_bcn_through_real_bot_gate_and_service",
    seed=_seed_real_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT}, query_params=_QUERY, headers=_HEADERS
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "data": {
                "items": [{"id": "legacy-bcn-binding", "target_id": f"{_BOT}:{_OWNER}"}]
            }
        },
    ),
)
def bcn_list_legacy():
    """Only the outbound BCN transport is substituted; Bot and channel services are real."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings",
    scenario="creates_direct_legacy_bcn_binding",
    seed=_seed_real_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={
            "robot_code": "robot-code",
            "client_id": "app-key",
            "client_secret": "dummy",
            "final_display": "final_only",
        },
    ),
    expect=ExpectSuccess(
        status=201, json_contains={"data": {"id": "legacy-bcn-binding"}}
    ),
)
def bcn_create_legacy():
    """A current Human Owner may create a BCN binding without engine synchronization."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings/{binding_id}",
    scenario="deletes_scoped_legacy_bcn_binding",
    seed=_seed_real_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT, "binding_id": "legacy-bcn-binding"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    expect=ExpectSuccess(status=200),
)
def bcn_delete_legacy():
    """Deleting an actual binding exercises Bot authorization and scoped BCN lookup."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings/{binding_id}",
    scenario="cannot_delete_foreign_binding",
    seed=_seed_real_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT, "binding_id": "foreign-binding"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    expect=ExpectError(status=404),
)
def bcn_delete_foreign():
    """Knowing an unrelated binding ID does not grant authority to delete it."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings",
    scenario="member_reads_real_owner_bcn_bindings",
    seed=_seed_member_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={**_QUERY, "owner_id": "resource-owner"},
        headers=_HEADERS,
    ),
    expect=ExpectSuccess(
        status=200, json_contains={"data": {"target_id": f"{_BOT}:resource-owner"}}
    ),
)
def bcn_member_read():
    """Collaborators address the actual Owner, not their own staff ID."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings",
    scenario="member_cannot_create_bcn_binding",
    seed=_seed_member_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params={**_QUERY, "owner_id": "resource-owner"},
        headers=_HEADERS,
        json_body={
            "robot_code": "robot-code",
            "client_id": "app-key",
            "client_secret": "dummy",
        },
    ),
    expect=ExpectError(status=404),
)
def bcn_member_write_denied():
    """Read permission does not permit binding writes."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels/bcn-bindings",
    scenario="missing_bot_bcn_is_not_visible",
    seed=_seed_real_bcn_channels,
    input=CaseInput(
        path_params={"bot_id": "missing-bot"}, query_params=_QUERY, headers=_HEADERS
    ),
    expect=ExpectError(status=404),
)
def bcn_missing_bot():
    """An authenticated user still needs access to the addressed Bot."""


def _boot_verifier() -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)


def _channel(*, status: str = "0") -> ChannelRecord:
    now = datetime(2026, 8, 19, tzinfo=UTC)
    return ChannelRecord(
        id=_CHANNEL_ID,
        type="dingding",
        description="Endpoint Channel",
        identity_id=_OWNER,
        bind_bot_id=_BOT,
        config={
            "client_id": "client-1",
            "client_secret": "secret-1",
            "allowlist": ["*"],
        },
        status=status,
        deleted=0,
        gmt_create=now,
        gmt_modified=now,
        env="test",
        stage="draft",
    )


def _seed_channel_surface(world, *, status: str = "0") -> None:
    _boot_verifier()
    make_bot(
        world,
        bot_id=_BOT,
        owner_id=_OWNER,
        bot_type="personal",
        status="ACTIVE",
    )
    record = _channel(status=status)

    def _list_channels(_self, **_kwargs):
        return [record]

    def _create_channel(_self, **_kwargs):
        return _CHANNEL_ID

    def _get_channel_by_id(_self, channel_id: int):
        return record if channel_id == _CHANNEL_ID else None

    def _update_channel(_self, **_kwargs):
        return None

    async def _set_channel_status(_self, _channel_id: int, _status: str):
        return None

    async def _sync_active_channel(_self, _channel_id: int):
        return None

    def _delete(_self, channel_id: int):
        return None

    bind_overrides(
        world,
        ChannelServiceProtocol,
        {
            "list_channels": _list_channels,
            "create_channel": _create_channel,
            "get_channel_by_id": _get_channel_by_id,
            "update_channel": _update_channel,
            "set_channel_status": _set_channel_status,
            "sync_active_channel": _sync_active_channel,
            "delete": _delete,
        },
    )


def _seed_channels(world) -> None:
    _seed_channel_surface(world)


def _seed_active_channel(world) -> None:
    _seed_channel_surface(world, status="1")


def _seed_auth_only(_world) -> None:
    _boot_verifier()


def _seed_channel_surface_with_failing_sync(
    world, *, failing: str, error: BaseException, status: str = "0"
) -> None:
    """Seed the channel surface with one sync method raising ``error``.

    Runtime-unavailable classification: an in-sandbox engine returning HTTP
    5xx must surface as ``ChannelSyncError`` — the fixed 502 — never as an
    unclassified 500 and never claiming a missing config file.
    """
    _boot_verifier()
    make_bot(
        world,
        bot_id=_BOT,
        owner_id=_OWNER,
        bot_type="personal",
        status="ACTIVE",
    )
    record = _channel(status=status)

    def _get_channel_by_id(_self, channel_id: int):
        return record if channel_id == _CHANNEL_ID else None

    def _update_channel(_self, **_kwargs):
        return None

    async def _raise_sync(*_args, **_kwargs):
        raise error

    methods = {
        "get_channel_by_id": _get_channel_by_id,
        "update_channel": _update_channel,
        failing: _raise_sync,
    }
    bind_overrides(world, ChannelServiceProtocol, methods)


def _seed_status_sync_fails(world) -> None:
    from agentclaw.community.plugin_api.sandbox_runtime import SandboxFileReadError

    _seed_channel_surface_with_failing_sync(
        world,
        failing="set_channel_status",
        error=SandboxFileReadError("ARCA file read failed"),
    )


def _seed_active_sync_fails(world) -> None:
    from agentclaw.community.core.devices.services.device_context import (
        DeviceOfflineError,
    )

    # PATCH only re-delivers an already-active row, so the seeded record must
    # carry status="1" for the artifact sync (and its failure) to be reached.
    _seed_channel_surface_with_failing_sync(
        world,
        failing="sync_active_channel",
        error=DeviceOfflineError("simulated inactive runtime"),
        status="1",
    )


def _wrong_user(
    *, path_params: dict[str, object], json_body: dict[str, object] | None = None
) -> CaseInput:
    return CaseInput(
        path_params=path_params,
        query_params={"user_id": "someone-else"},
        headers=_HEADERS,
        json_body=json_body,
    )


# Channels collection


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels",
    scenario="lists_owned_channels",
    seed=_seed_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT}, query_params=_QUERY, headers=_HEADERS
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": [{"id": _CHANNEL_ID}]},
    ),
)
def list_channels_happy():
    """An owner can list the Bot's safe Channel projections."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(path_params={"bot_id": _BOT}),
    expect=ExpectError(status=403),
)
def list_channels_wrong_user():
    """The explicit user_id must match the verified human principal."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/channels",
    scenario="creates_inactive_channel",
    seed=_seed_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body=_CREATE_BODY,
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={"code": 201000, "data": {"id": _CHANNEL_ID}},
    ),
)
def create_channel_happy():
    """A valid DingTalk configuration creates an inactive draft Channel."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/channels",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(path_params={"bot_id": _BOT}, json_body=_CREATE_BODY),
    expect=ExpectError(status=403),
)
def create_channel_wrong_user():
    """A caller cannot create a Channel while naming another user_id."""


# One Channel


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="gets_owned_channel",
    seed=_seed_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"id": _CHANNEL_ID}},
    ),
)
def get_channel_happy():
    """An owned Channel is readable inside its Bot scope."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID}),
    expect=ExpectError(status=403),
)
def get_channel_wrong_user():
    """A mismatched explicit user_id is refused before Channel lookup."""


@endpoint_test(
    method="PATCH",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="updates_channel_description",
    seed=_seed_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"description": "Updated"},
    ),
    expect=ExpectSuccess(status=200, json_contains={"code": 200000}),
)
def update_channel_happy():
    """An owner can update a draft Channel."""


@endpoint_test(
    method="PATCH",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        json_body={"description": "Updated"},
    ),
    expect=ExpectError(status=403),
)
def update_channel_wrong_user():
    """A caller cannot update a Channel while naming another user_id."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}/status",
    scenario="keeps_channel_active",
    seed=_seed_active_channel,
    input=CaseInput(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"status": "active"},
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"status": "active"}},
    ),
)
def update_channel_status_happy():
    """A valid public status is accepted and returned."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}/status",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        json_body={"status": "active"},
    ),
    expect=ExpectError(status=403),
)
def update_channel_status_wrong_user():
    """A mismatched explicit user_id cannot change Channel status."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="deletes_inactive_channel",
    seed=_seed_channels,
    input=CaseInput(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"deleted": True}}
    ),
)
def delete_channel_happy():
    """An inactive Channel can be removed from its Bot."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID}),
    expect=ExpectError(status=403),
)
def delete_channel_wrong_user():
    """A caller cannot delete a Channel while naming another user_id."""


# Bot Space assignment


def _seed_bot_and_team_space(world) -> None:
    _boot_verifier()
    make_bot(
        world,
        bot_id=_BOT,
        owner_id=_OWNER,
        bot_type="personal",
        status="ACTIVE",
    )
    world.get(SpaceServiceProtocol).create_team(
        name="Bot Workshop Team", creator_id=_OWNER
    )


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/space",
    scenario="moves_bot_to_joined_space",
    seed=_seed_bot_and_team_space,
    input=CaseInput(
        path_params={"bot_id": _BOT},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"space_id": 1},
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"bot_id": _BOT, "space_id": 1, "changed": True},
        },
    ),
)
def change_bot_space_happy():
    """An owned Bot can move to a team Space its owner belongs to."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/space",
    scenario="wrong_user",
    seed=_seed_auth_only,
    input=_wrong_user(path_params={"bot_id": _BOT}, json_body={"space_id": 1}),
    expect=ExpectError(status=403),
)
def change_bot_space_wrong_user():
    """The mutation cannot be performed for a different explicit user_id."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}/status",
    scenario="runtime_read_failure_maps_channel_sync_error",
    seed=_seed_status_sync_fails,
    input=CaseInput(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"status": "active"},
    ),
    expect=ExpectError(
        status=502,
        json_contains={"message": "Channel synchronization failed"},
    ),
)
def update_channel_status_runtime_read_failure():
    """An unavailable runtime read maps to the fixed 502 sync-error envelope."""


@endpoint_test(
    method="PATCH",
    path="/openapi/v1/bots/{bot_id}/channels/{channel_id}",
    scenario="device_offline_active_sync_maps_channel_sync_error",
    seed=_seed_active_sync_fails,
    input=CaseInput(
        path_params={"bot_id": _BOT, "channel_id": _CHANNEL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"description": "Updated"},
    ),
    expect=ExpectError(
        status=502,
        json_contains={"message": "Channel synchronization failed"},
    ),
)
def update_channel_device_offline_active_sync():
    """A device-offline artifact sync maps to the same fixed 502 envelope."""
