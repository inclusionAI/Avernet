"""Endpoint tests for GET /api/service-bot/publish/{bot_id}/binding."""
from __future__ import annotations

import logging

import pytest

from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_OWNER = "u_bind"
_BOT_ID = "bind_bot"
_BINDING_ID = 123

_ENDPOINT = "/api/service-bot/publish/{bot_id}/binding"


def _seed_binding_happy(world) -> None:
    """Seed a bot and a publish record for binding query."""
    from tests.community.factories.access import make_staff_user
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository

    make_staff_user(world, user_id=_OWNER)

    # Create a bot
    binding_repo = world.get(DeviceBindingRepository)
    binding_id = binding_repo.insert_binding(
        entity_id=_OWNER,
        entity_type="staff",
        device_id="device-verify",
        device_provider="teclaw",
        env="dev",
        device_props={},
        status="ACTIVE",
        apply_reason="seed",
        applied_by=_OWNER,
    )

    bot_repo = world.get(BotRepository)
    bot = bot_repo.insert({
        "bot_id": _BOT_ID,
        "bot_name": "Binding Bot",
        "owner_id": _OWNER,
        "owner_name": _OWNER,
        "bot_type": "service",
        "status": "ACTIVE",
        "entity_id": _OWNER,
        "entity_type": "staff",
        "creator_id": _OWNER,
        "active_engine": "teclaw",
        "binding_id": binding_id,
    })

    # Create a publish record with binding info
    world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"],
        "source_bot_id": _BOT_ID,
        "publish_bot_id": _BOT_ID,
        "name": "Binding Bot",
        "owner_id": _OWNER,
        "permission_owner": _OWNER,
        "status": PublishStatus.SUCCESS,
        "version": 1,
        "env": "dev",
        "ext": {
            "binding": {
                "verify": binding_id,
                "online": binding_id,
            }
        },
    })


def _seed_binding_error(world) -> None:
    """Seed without the target bot - triggers BotNotFoundError."""
    from tests.community.factories.access import make_staff_user
    make_staff_user(world, user_id=_OWNER)
    # No bot, no publish record - will cause BotNotFoundError


@endpoint_test(
    method="GET",
    path=_ENDPOINT,
    scenario="happy",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"owner_id": _OWNER, "stage": "online"},
    ),
    seed=_seed_binding_happy,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": True,
            "data": {"active_runtime_engine_type": ""},
        },
    ),
)
def get_binding_happy():
    """Happy path: query binding info for online stage succeeds."""


@endpoint_test(
    method="GET",
    path=_ENDPOINT,
    scenario="error",
    input=CaseInput(
        path_params={"bot_id": "nonexistent_bot"},
        query_params={"owner_id": _OWNER, "stage": "online"},
    ),
    seed=_seed_binding_error,
    expect=ExpectError(status=200, json_contains={"success": False, "error_code": 404}),
)
def get_binding_error():
    """Error path: bot not found returns 404."""


@endpoint_test(
    method="GET",
    path=_ENDPOINT,
    scenario="happy_default_tag",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={"owner_id": _OWNER, "stage": "online", "default_tag": "default"},
    ),
    seed=_seed_binding_happy,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": True,
        },
    ),
)
def get_binding_with_default_tag():
    """default_tag query param is accepted and passed through."""


def _seed_binding_service_bot_draft_only(world) -> None:
    """Seed a service bot that only has a draft publish record.

    Because no ``validating`` or ``success`` publish record exists yet, stage
    lookups for ``verify`` and ``online`` should classify the miss as 404
    not-found while ``draft`` still resolves the bot's draft binding.
    """
    from tests.community.factories.access import make_staff_user
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository

    make_staff_user(world, user_id=_OWNER)

    binding_repo = world.get(DeviceBindingRepository)
    binding_id = binding_repo.insert_binding(
        entity_id=_OWNER,
        entity_type="staff",
        device_id="device-draft-only",
        device_provider="teclaw",
        env="dev",
        device_props={},
        status="ACTIVE",
        apply_reason="seed",
        applied_by=_OWNER,
    )

    bot_repo = world.get(BotRepository)
    bot = bot_repo.insert({
        "bot_id": _BOT_ID,
        "bot_name": "Binding Bot",
        "owner_id": _OWNER,
        "owner_name": _OWNER,
        "bot_type": "service",
        "status": "ACTIVE",
        "entity_id": _OWNER,
        "entity_type": "staff",
        "creator_id": _OWNER,
        "active_engine": "teclaw",
        "binding_id": binding_id,
    })

    world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"],
        "source_bot_id": _BOT_ID,
        "publish_bot_id": _BOT_ID,
        "name": "Binding Bot",
        "owner_id": _OWNER,
        "permission_owner": _OWNER,
        "status": PublishStatus.DRAFT,
        "version": 1,
        "env": "dev",
        "ext": {},
    })


def _seed_binding_service_bot_missing_stage_binding(world) -> None:
    """Seed a published service bot whose SUCCESS publish record lacks stage binding."""
    from tests.community.factories.access import make_staff_user
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository

    make_staff_user(world, user_id=_OWNER)

    binding_repo = world.get(DeviceBindingRepository)
    binding_id = binding_repo.insert_binding(
        entity_id=_OWNER,
        entity_type="staff",
        device_id="device-draft-only",
        device_provider="teclaw",
        env="dev",
        device_props={},
        status="ACTIVE",
        apply_reason="seed",
        applied_by=_OWNER,
    )

    bot_repo = world.get(BotRepository)
    bot = bot_repo.insert({
        "bot_id": _BOT_ID,
        "bot_name": "Binding Bot",
        "owner_id": _OWNER,
        "owner_name": _OWNER,
        "bot_type": "service",
        "status": "ACTIVE",
        "entity_id": _OWNER,
        "entity_type": "staff",
        "creator_id": _OWNER,
        "active_engine": "teclaw",
        "binding_id": binding_id,
    })

    world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"],
        "source_bot_id": _BOT_ID,
        "publish_bot_id": _BOT_ID,
        "name": "Binding Bot",
        "owner_id": _OWNER,
        "permission_owner": _OWNER,
        "status": PublishStatus.SUCCESS,
        "version": 1,
        "env": "dev",
        "ext": {},
    })


@pytest.mark.parametrize(
    ("stage", "missing_wording"),
    [
        ("verify", "No validating publish found for service bot"),
        ("online", "No success publish found for service bot"),
    ],
)
@pytest.mark.asyncio
async def test_stage_publish_missing_returns_404_at_warning(
    world, async_client, caplog, stage, missing_wording
):
    """Draft-only service bot specific-stage misses return error_code=404 at WARNING."""
    _seed_binding_service_bot_draft_only(world)

    with caplog.at_level(logging.WARNING, logger="start"):
        response = await async_client.get(
            f"/api/service-bot/publish/{_BOT_ID}/binding",
            params={"owner_id": _OWNER, "stage": stage},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] == 404
    assert missing_wording in body["message"], body["message"]

    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING
        and "[get_bot_stage_binding_info]" in r.getMessage()
        and f"stage={stage}" in r.getMessage()
        and missing_wording in r.getMessage()
    ]
    assert warnings, (
        f"Expected WARNING log for specific stage={stage} publish miss, "
        f"got {[r.getMessage() for r in caplog.records]}"
    )
    # BaaS 的 get_binding(stage="all") 在客户端拆成 online -> verify -> draft
    # 三次请求，Backend 永不收到 stage="all"；缺失阶段属确定性 404，不得打 ERROR。
    errors = [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR and "Publish not found" in r.getMessage()
    ]
    assert not errors, f"Specific stage miss must not emit ERROR logs: {[r.getMessage() for r in errors]}"


@pytest.mark.asyncio
async def test_draft_only_service_bot_draft_stage_still_succeeds(world, async_client):
    """Non-regression: the same draft-only service bot still resolves stage=draft."""
    _seed_binding_service_bot_draft_only(world)

    response = await async_client.get(
        f"/api/service-bot/publish/{_BOT_ID}/binding",
        params={"owner_id": _OWNER, "stage": "draft"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True
    assert body["data"]["device_id"] == "device-draft-only"


@pytest.mark.asyncio
async def test_missing_stage_binding_in_publish_ext_stays_500_at_error(
    world, async_client, caplog
):
    """Counterexample: a SUCCESS publish record missing stage binding remains 500 + ERROR."""
    _seed_binding_service_bot_missing_stage_binding(world)

    with caplog.at_level(logging.WARNING, logger="start"):
        response = await async_client.get(
            f"/api/service-bot/publish/{_BOT_ID}/binding",
            params={"owner_id": _OWNER, "stage": "online"},
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] == 500
    assert "Service bot missing online stage binding" in body["message"]

    errors = [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR
        and "[get_bot_stage_binding_info]" in r.getMessage()
    ]
    assert errors, f"Expected ERROR log for data-integrity fault, got {[r.getMessage() for r in caplog.records]}"
