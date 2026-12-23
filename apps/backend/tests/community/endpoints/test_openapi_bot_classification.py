"""Registered endpoint cases for Gateway-facing Bot classification."""

from __future__ import annotations

import time

import jwt

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_PATH = "/openapi/v1/bots/{bot_id}/classification"
_BOT_ID = "classification-endpoint-bot"
_OWNER_ID = "classification-bot-owner"
_TENANT = DEFAULT_AVERNET_TENANT
_KEY = "classification-endpoint-test-signing-key"


class _Secret:
    secret_user = "test"
    secret_value = _KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _headers() -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 3600,
            "principals": [
                {
                    "type": "user",
                    "subject": {
                        "id": "classification-viewer",
                        "username": "viewer@example.test",
                    },
                }
            ],
        },
        _KEY,
        algorithm="HS256",
    )
    return {PRINCIPAL_HEADER: token}


def _seed_bot(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    with avernet_tenant_scope(_TENANT):
        world.get(BotRepository).insert(
            {
                "bot_id": _BOT_ID,
                "bot_name": "Classification Bot",
                "owner_id": _OWNER_ID,
                "owner_name": _OWNER_ID,
                "entity_id": _OWNER_ID,
                "entity_type": "staff",
                "creator_id": _OWNER_ID,
                "status": "ACTIVE",
                "active_engine": "openclaw",
                "bot_type": "service",
            }
        )


def _assert_minimal_projection(response, _world) -> None:
    # Minimal projection stays an allowlist; the seeded Bot carries no
    # publications, so the newest-record stage rule resolves it to draft.
    assert response.json()["data"] == {
        "bot_id": _BOT_ID,
        "bot_type": "service",
        "stage": "draft",
    }


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="authenticated_non_owner_classification",
    seed=_seed_bot,
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"entity_id": _OWNER_ID},
        headers=_headers(),
    ),
    expect=ExpectSuccess(status=200, json_contains={"code": 200000}),
    extra_assertions=(_assert_minimal_projection,),
)
def classification_ok():
    """The assembled app resolves classification through the real Service API."""


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="bot_not_found",
    seed=_seed_bot,
    input=CaseInput(
        path_params={"bot_id": "classification-missing-bot"}, headers=_headers()
    ),
    expect=ExpectError(status=404, json_contains={"code": 404000, "data": None}),
)
def classification_not_found():
    """An authenticated missing-Bot lookup returns the public error envelope."""


@endpoint_test(
    method="GET",
    path=_PATH,
    scenario="authentication_required",
    seed=_seed_bot,
    input=CaseInput(path_params={"bot_id": _BOT_ID}),
    expect=ExpectError(status=401, json_contains={"code": 401000, "data": None}),
)
def classification_unauthenticated():
    """The assembled public authentication guard rejects anonymous callers."""


# ---------------------------------------------------------------------------
# Bounded batch: POST /openapi/v1/bots/classifications/queries
# ---------------------------------------------------------------------------
_BATCH_PATH = "/openapi/v1/bots/classifications/queries"


def _assert_batch_items(response, _world) -> None:
    items = response.json()["data"]["items"]
    # 精确命中:复合寻址回显 entity_id,未纳管的第二标识静默省略(缺席≠报错),
    # 服务 Bot 无发布记录 → stage 落 draft。
    assert items == [
        {
            "bot_id": _BOT_ID,
            "entity_id": _OWNER_ID,
            "bot_type": "service",
            "stage": "draft",
        }
    ]


@endpoint_test(
    method="POST",
    path=_BATCH_PATH,
    scenario="ok_batch_resolves_and_omits_misses",
    seed=_seed_bot,
    input=CaseInput(
        headers=_headers(),
        json_body={
            "bots": [
                {"bot_id": _BOT_ID, "entity_id": _OWNER_ID},
                {"bot_id": "classification-missing-bot"},
            ]
        },
    ),
    expect=ExpectSuccess(status=200, json_contains={"code": 200000}),
    extra_assertions=(_assert_batch_items,),
)
def classification_batch_ok():
    """The bounded batch classifies the seeded Bot and omits the unknown one."""


@endpoint_test(
    method="POST",
    path=_BATCH_PATH,
    scenario="authentication_required",
    seed=_seed_bot,
    input=CaseInput(json_body={"bots": [{"bot_id": _BOT_ID}]}),
    expect=ExpectError(status=401, json_contains={"code": 401000, "data": None}),
)
def classification_batch_unauthenticated():
    """The batch inherits the single lookup's public authentication guard."""
