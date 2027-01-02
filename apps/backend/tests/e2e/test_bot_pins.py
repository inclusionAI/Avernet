"""User-level Bot pin preferences on the real Backend service API."""

from __future__ import annotations

from avernet_e2e.marker import e2e_case

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)


@e2e_case(
    id="BACKEND-BOT-PIN-001",
    suite="backend-bot-pins",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/pins",
        "PUT /openapi/v1/bots/pins/{bot_id}",
    ],
    summary=(
        "Pin and unpin an owned Bot in one conversation list, read it back, "
        "and keep a second user's empty list isolated."
    ),
)
def test_bot_pin_roundtrip(world, signed_api, e2e_recorder, resource_registry):
    call, owner = signed_api
    bot = "pin-" + e2e_recorder.case_run_id
    scope = "conversation:managed"
    pins = "/openapi/v1/bots/pins"

    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        world.get(BotRepository).insert(
            dict(
                bot_id=bot,
                bot_name=bot,
                owner_id=owner,
                owner_name=owner,
                bot_type="personal",
                status="ACTIVE",
                entity_id=owner,
                entity_type="staff",
                creator_id=owner,
                active_engine="openclaw",
            )
        )
    resource_registry.register(
        "Bot pin fixture",
        bot,
        lambda: call(
            "PUT",
            f"{pins}/{bot}",
            body={"scope": scope, "pinned": False},
        ),
    )

    empty = call("GET", pins, query={"scope": scope})
    e2e_recorder.expect("initial list is empty", empty, {
        "scope": scope,
        "max_pins": 5,
        "items": [],
    })

    pinned = call("PUT", f"{pins}/{bot}", body={"scope": scope, "pinned": True})
    e2e_recorder.expect("pin accepted", pinned["pinned"], True)
    e2e_recorder.expect("pin ordered first", pinned["sort_order"], 1)

    listed = call("GET", pins, query={"scope": scope})
    e2e_recorder.expect(
        "pinned bot is listed",
        [item["bot_id"] for item in listed["items"]],
        [bot],
    )

    other = call("GET", pins, query={"scope": scope}, actor="other-" + owner)
    e2e_recorder.expect("other user's list is isolated", other["items"], [])

    call("PUT", f"{pins}/{bot}", body={"scope": scope, "pinned": False})
    after = call("GET", pins, query={"scope": scope})
    e2e_recorder.expect("unpin removes the row", after["items"], [])
