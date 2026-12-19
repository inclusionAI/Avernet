"""Endpoint cases for the lossless service-Bot release control API.

Covers the four publish-flow control routes with a real app and per-test DI:
the long-running flow service is substituted; the publish record, bot and
collaborator permission path are real.
"""

from __future__ import annotations

from agentclaw.community.api.publish_flow_service import PublishFlowServiceProtocol
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_overrides,
    endpoint_test,
)

_OWNER = "lossless-owner"
_BOT = "lossless-bot"
_PUBLISH = 1
_HEADERS = {"x-user-id": _OWNER}

_STATUS = "/api/service-bot/publish/{publish_id}/lossless"
_ADVANCE = "/api/service-bot/publish/{publish_id}/lossless/advance"
_ROLLBACK = "/api/service-bot/publish/{publish_id}/lossless/rollback"
_FINALIZE = "/api/service-bot/publish/{publish_id}/lossless/finalize"


def _seed_publish(world) -> None:
    bot = make_bot(world, bot_id=_BOT, owner_id=_OWNER)
    world.get(BotPublishRepositoryProtocol).insert(
        {
            "source_bot_pk": bot["id"],
            "source_bot_id": _BOT,
            "publish_bot_id": _BOT,
            "name": "Lossless source",
            "owner_id": _OWNER,
            "permission_owner": _OWNER,
            "status": PublishStatus.SUCCESS,
            "version": 1,
            "env": get_current_env(),
        }
    )


def _get_ok(self, publish_id):
    return {"publish_id": publish_id, "state": "ready"}


def _advance_ok(self, publish_id, *, operator, target_percent=None):
    return {
        "publish_id": publish_id,
        "traffic_percent": target_percent or 10,
        "operator": operator,
    }


def _rollback_ok(self, publish_id, *, operator):
    return {"publish_id": publish_id, "state": "rolled_back", "operator": operator}


def _finalize_ok(self, publish_id, *, operator):
    return {"publish_id": publish_id, "state": "retired", "operator": operator}


def _raise(self, *args, **kwargs):
    raise PublishFlowServiceError("lossless release rejected")


def _seed_happy(world) -> None:
    _seed_publish(world)
    bind_overrides(
        world,
        PublishFlowServiceProtocol,
        {
            "get_lossless_release": _get_ok,
            "advance_lossless_release": _advance_ok,
            "rollback_lossless_release": _rollback_ok,
            "finalize_lossless_release": _finalize_ok,
        },
    )


def _seed_error(world) -> None:
    _seed_publish(world)
    bind_overrides(
        world,
        PublishFlowServiceProtocol,
        {
            "get_lossless_release": _raise,
            "advance_lossless_release": _raise,
            "rollback_lossless_release": _raise,
            "finalize_lossless_release": _raise,
        },
    )


@endpoint_test(
    method="GET",
    path=_STATUS,
    scenario="lossless_status_ok",
    input=CaseInput(path_params={"publish_id": _PUBLISH}, headers=_HEADERS),
    seed=_seed_happy,
    expect=ExpectSuccess(
        status=200, json_contains={"success": True, "data": {"state": "ready"}}
    ),
)
def lossless_status_ok():
    pass


@endpoint_test(
    method="GET",
    path=_STATUS,
    scenario="lossless_status_error",
    input=CaseInput(path_params={"publish_id": _PUBLISH}, headers=_HEADERS),
    seed=_seed_error,
    expect=ExpectError(status=200, json_contains={"success": False, "error_code": 400}),
)
def lossless_status_error():
    pass


@endpoint_test(
    method="POST",
    path=_ADVANCE,
    scenario="lossless_advance_ok",
    input=CaseInput(
        path_params={"publish_id": _PUBLISH},
        json_body={"target_percent": 20},
        headers=_HEADERS,
    ),
    seed=_seed_happy,
    expect=ExpectSuccess(
        status=200,
        json_contains={"success": True, "data": {"traffic_percent": 20}},
    ),
)
def lossless_advance_ok():
    pass


@endpoint_test(
    method="POST",
    path=_ADVANCE,
    scenario="lossless_advance_error",
    input=CaseInput(
        path_params={"publish_id": _PUBLISH},
        json_body={"target_percent": 20},
        headers=_HEADERS,
    ),
    seed=_seed_error,
    expect=ExpectError(status=200, json_contains={"success": False, "error_code": 400}),
)
def lossless_advance_error():
    pass


@endpoint_test(
    method="POST",
    path=_ROLLBACK,
    scenario="lossless_rollback_ok",
    input=CaseInput(path_params={"publish_id": _PUBLISH}, headers=_HEADERS),
    seed=_seed_happy,
    expect=ExpectSuccess(
        status=200, json_contains={"success": True, "data": {"state": "rolled_back"}}
    ),
)
def lossless_rollback_ok():
    pass


@endpoint_test(
    method="POST",
    path=_ROLLBACK,
    scenario="lossless_rollback_error",
    input=CaseInput(path_params={"publish_id": _PUBLISH}, headers=_HEADERS),
    seed=_seed_error,
    expect=ExpectError(status=200, json_contains={"success": False, "error_code": 400}),
)
def lossless_rollback_error():
    pass


@endpoint_test(
    method="POST",
    path=_FINALIZE,
    scenario="lossless_finalize_ok",
    input=CaseInput(path_params={"publish_id": _PUBLISH}, headers=_HEADERS),
    seed=_seed_happy,
    expect=ExpectSuccess(
        status=200, json_contains={"success": True, "data": {"state": "retired"}}
    ),
)
def lossless_finalize_ok():
    pass


@endpoint_test(
    method="POST",
    path=_FINALIZE,
    scenario="lossless_finalize_error",
    input=CaseInput(path_params={"publish_id": _PUBLISH}, headers=_HEADERS),
    seed=_seed_error,
    expect=ExpectError(status=200, json_contains={"success": False, "error_code": 400}),
)
def lossless_finalize_error():
    pass
