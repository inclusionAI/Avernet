"""Endpoint tests for GET /api/service-bot/publish/{publish_id}/engine-config.

Tests the following endpoint from ``adapters/http/service_bot/router_publish.py``:
- GET /api/service-bot/publish/{publish_id}/engine-config

This endpoint retrieves engine configuration based on publish record status.
The endpoint uses CollaboratorPermissionInterceptor which checks if the user
has permission (owner has automatic access).
"""
from __future__ import annotations

import json
import logging

import pytest

from agentclaw.community.adapters.http.service_bot import router_publish
from agentclaw.community.core.service_bot.repository.models import BotPublishModel, PublishStatus
from agentclaw.community.plugin_api.database import DatabasePlugin
from tests.community.factories.access import make_staff_user
from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)


def _seed_publish_record(
    world,
    *,
    publish_id: int,
    owner_id: str,
    status: str,
    build_target_path: str | None = None,
    binding: dict | None = None,
) -> None:
    """Seed a user and a publish record for testing.

    The user ID must match the owner_id for the permission check to pass
    (owner has automatic access).

    Uses BotPublishModel directly to insert with a specific ID (the repository
    insert() method ignores the id field due to autoincrement).
    """
    make_staff_user(world, user_id=owner_id)

    bot = make_bot(world, bot_id="bot-test-001", owner_id=owner_id, active_engine="openclaw")

    ext: dict = {}
    if build_target_path is not None:
        ext["build_target_path"] = build_target_path
    if binding is not None:
        ext["binding"] = binding
    ext_json = json.dumps(ext, ensure_ascii=False) if ext else None

    db = world.get(DatabasePlugin)
    with db.orm_session() as session:
        row = BotPublishModel(
            id=publish_id,
            source_bot_pk=bot["id"],
            source_bot_id="bot-test-001",
            publish_bot_id="bot-test-001-pub",
            name="Test Bot",
            owner_id=owner_id,
            status=status,
            version=1,
            permission_owner=owner_id,
            ext=ext_json,
        )
        session.add(row)
        session.flush()


# ============================================================================
# Happy path — resolvable stage binding, config file absent on the device → {}
# (real DI: local binding resolves via resolve_for_binding → LocalDeviceFileSystem
# pathlib mode; the missing config file yields success + empty config).
# ============================================================================


def _seed_publish_with_local_binding(world, *, publish_id: int, owner_id: str) -> None:
    make_staff_user(world, user_id=owner_id)
    # This case exercises the real local filesystem, not the BaaS transport.
    bind_id = world.get(DeviceBindingRepository).insert_binding(
        entity_id=owner_id, entity_type="staff", device_id=f"loc_{publish_id}",
        device_provider="local", env="dev", device_props={"openclaw_port": 18789},
        status="ACTIVE", apply_reason="config read test", applied_by=owner_id,
    )
    bot = make_bot(world, bot_id="bot-test-001", owner_id=owner_id, active_engine="openclaw", binding_id=bind_id)
    db = world.get(DatabasePlugin)
    with db.orm_session() as session:
        session.add(BotPublishModel(
            id=publish_id,
            source_bot_pk=bot["id"],
            source_bot_id="bot-test-001",
            publish_bot_id="bot-test-001-pub",
            name="Test Bot",
            owner_id=owner_id,
            status=PublishStatus.SUCCESS,
            version=1,
            permission_owner=owner_id,
            ext=json.dumps({"binding": {"online": bind_id}}, ensure_ascii=False),
        ))
        session.flush()


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="ok_empty_config",
    input=CaseInput(
        path_params={"publish_id": 1000},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: _seed_publish_with_local_binding(
        world, publish_id=1000, owner_id="u_publish_owner",
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"success": True, "data": {}},
    ),
)
def get_publish_engine_config_ok_empty():
    """A resolvable stage binding with no config file on the device returns success + {}."""


# ============================================================================
# Validating status with no verify binding → business error (not masked empty)
# ============================================================================


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="validating_no_binding_surfaces_error",
    input=CaseInput(
        path_params={"publish_id": 1001},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: _seed_publish_record(
        world,
        publish_id=1001,
        owner_id="u_publish_owner",
        status=PublishStatus.VALIDATING,
        build_target_path="/tmp/test_build",  # ext present but no binding
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "error_code": 409},
    ),
)
def get_publish_engine_config_validating_no_binding():
    """A validating publish with no verify-stage binding surfaces a business error (409, not empty config)."""


# ============================================================================
# Error Path - Publish record not found
# ============================================================================


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="not_found",
    input=CaseInput(
        path_params={"publish_id": 4040},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: make_staff_user(world, user_id="u_publish_owner"),
    expect=ExpectError(
        status=200,
        json_contains={
            "success": False,
            "error_code": 404,
        },
    ),
)
def get_publish_engine_config_not_found():
    """GET /api/service-bot/publish/{publish_id}/engine-config returns 404 for non-existent publish."""


# ============================================================================
# No stage binding → business error (409 conflict, not masked as empty config).
# A SUCCESS record with an empty binding dict and a missing binding row are the
# same DeviceNotBoundError contract raised by EngineConfigService/ the resolver.
# ============================================================================


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="no_stage_binding_surfaces_error",
    input=CaseInput(
        path_params={"publish_id": 1002},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: _seed_publish_record(
        world,
        publish_id=1002,
        owner_id="u_publish_owner",
        status=PublishStatus.SUCCESS,
        binding={},  # no online/verify → no stage bind_id
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "error_code": 409},
    ),
)
def get_publish_engine_config_no_stage_binding():
    """A publish with no active-stage binding surfaces a business error (not empty config)."""


# ============================================================================
# Missing binding row → the same DeviceNotBoundError contract as above, at the
# resolver layer: a bogus bind_id makes DeviceContextResolver.resolve_for_binding
# raise DeviceNotBoundError (binding row absent), which the router classifies
# as the 409 business error — never masked as an empty config.
# ============================================================================


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="unresolvable_binding_surfaces_error",
    input=CaseInput(
        path_params={"publish_id": 1003},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: _seed_publish_record(
        world,
        publish_id=1003,
        owner_id="u_publish_owner",
        status=PublishStatus.SUCCESS,
        binding={"online": 9999999},  # binding row does not exist → resolve raises DeviceNotBoundError
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "error_code": 409},
    ),
)
def get_publish_engine_config_unresolvable_binding():
    """A publish whose stage binding row is missing surfaces the 409 business error, not an empty config."""


# ============================================================================
# Draft (never-published) publish record → the deterministic no-binding state
# observed in production: select_stage_bind_id has no online/verify binding to
# pick for a draft, so the read answers the 409 conflict with a stable message
# and must never reach ERROR logs (which feed the alarm/ticket pipeline).
# ============================================================================


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="draft_no_binding",
    input=CaseInput(
        path_params={"publish_id": 1004},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: _seed_publish_record(
        world,
        publish_id=1004,
        owner_id="u_publish_owner",
        status=PublishStatus.DRAFT,  # never staged/published → no binding in ext
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "error_code": 409},
    ),
)
def get_publish_engine_config_draft_no_binding():
    """A draft publish record answers 409 (no active-stage binding), not an empty config."""


@pytest.mark.asyncio
async def test_publish_engine_config_draft_no_binding_is_classified_not_errored(world, async_client, caplog):
    """The draft no-binding response is classified: an INFO record, zero ERROR records.

    The production defect this guards against was a recurring production
    alert fired every time an unpublished draft publish record was read at this endpoint;
    the acceptance contract of the classification is that the deterministic
    no-binding state answers 409 with a stable message and logs at INFO, never
    at ERROR (mirroring the assert-at-WARNING shape of the collaborator role
    rejection cases).
    """
    _seed_publish_record(world, publish_id=1005, owner_id="u_publish_owner", status=PublishStatus.DRAFT)
    with caplog.at_level(logging.INFO, logger=router_publish.logger.name):
        response = await async_client.get(
            "/api/service-bot/publish/1005/engine-config",
            headers={"x-user-id": "u_publish_owner"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False
    assert body["error_code"] == 409, f"Expected the 409 classification, got {body.get('error_code')}"
    assert body["data"] is None
    assert body["message"] == "发布单暂无生效阶段设备绑定", body.get("message")
    infos = [
        r for r in caplog.records
        if r.levelno == logging.INFO
        and "[get_publish_engine_config] no active-stage binding" in r.getMessage()
    ]
    assert infos, (
        "Expected the classified INFO record from [get_publish_engine_config], "
        f"saw: {[r.getMessage() for r in caplog.records]}"
    )
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not errors, (
        "A draft publish engine-config read must never reach ERROR logs "
        f"(it feeds the alarm pipeline), saw: {[r.getMessage() for r in errors]}"
    )


# ============================================================================
# A binding row that exists but carries an unregistered device provider →
# UnknownProviderError stays on the generic 500 path: the 409 classification
# covers DeviceNotBoundError only, and the catch-all must keep answering real
# unexpected failures with the ERROR log + 500 envelope.
# ============================================================================


def _seed_publish_with_unknown_provider_binding(world, *, publish_id: int, owner_id: str) -> None:
    """Seed a real binding row whose device_provider is not registered in the resolver."""
    make_staff_user(world, user_id=owner_id)
    bind_id = world.get(DeviceBindingRepository).insert_binding(
        entity_id=owner_id, entity_type="staff", device_id=f"unk_{publish_id}",
        device_provider="unknown-provider-for-test", env="dev", device_props={},
        status="ACTIVE", apply_reason="classification counterexample", applied_by=owner_id,
    )
    bot = make_bot(world, bot_id="bot-test-001", owner_id=owner_id, active_engine="openclaw")
    db = world.get(DatabasePlugin)
    with db.orm_session() as session:
        session.add(BotPublishModel(
            id=publish_id,
            source_bot_pk=bot["id"],
            source_bot_id="bot-test-001",
            publish_bot_id="bot-test-001-pub",
            name="Test Bot",
            owner_id=owner_id,
            status=PublishStatus.SUCCESS,
            version=1,
            permission_owner=owner_id,
            ext=json.dumps({"binding": {"online": bind_id}}, ensure_ascii=False),
        ))
        session.flush()


@endpoint_test(
    method="GET",
    path="/api/service-bot/publish/{publish_id}/engine-config",
    scenario="unknown_provider_binding_surfaces_error",
    input=CaseInput(
        path_params={"publish_id": 1006},
        headers={"x-user-id": "u_publish_owner"},
    ),
    seed=lambda world: _seed_publish_with_unknown_provider_binding(
        world,
        publish_id=1006,
        owner_id="u_publish_owner",
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "error_code": 500},
    ),
)
def get_publish_engine_config_unknown_provider_binding():
    """An unknown device provider on the stage binding stays a generic 500 business error."""
