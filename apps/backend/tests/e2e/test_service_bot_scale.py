"""Exercise public service-Bot scaling through real auth, DI, DB and BaaS HTTP transport."""
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-PUBLISH-009",
    suite="backend-publication",
    layer="service-api",
    state="ready",
    covers=["POST /openapi/v1/bots/{bot_id}/lifecycle/scale"],
    summary="Scale an allowlisted service Bot within its CPU capacity and reject requests exceeding capacity",
)
def test_service_bot_scale_with_capacity_gate(
    world, signed_api, resource_registry, e2e_recorder
):
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from tests.community.endpoints.test_openapi_service_bot_scale import (
        _ACTOR,
        _BAAS_PUBLISH_ID,
        _BOT,
        _BOT_UUID,
        _ENTITY,
        seed_scale_bot,
    )

    seeded = seed_scale_bot(world, seed_verifier=False)
    pub = seeded["publication"]
    call, _ = signed_api

    over = call(
        "POST",
        f"/openapi/v1/bots/{_BOT}/lifecycle/scale",
        status=403,
        actor=_ACTOR,
        query={"entity_id": _ENTITY},
        body={"count": 5},
    )
    e2e_recorder.expect("over-capacity request rejected without payload", over, None)
    bot_before = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    e2e_recorder.expect(
        "over-capacity leaves device_count unchanged",
        bot_before["ext"]["service_bot_config"]["device_count"],
        1,
    )

    accepted = call(
        "POST",
        f"/openapi/v1/bots/{_BOT}/lifecycle/scale",
        status=202,
        actor=_ACTOR,
        query={"entity_id": _ENTITY},
        body={"count": 4},
    )
    e2e_recorder.expect("scale accepted", accepted["accepted"], True)
    e2e_recorder.expect(
        "resolved identity and BaaS publish",
        (
            accepted["bot_id"],
            accepted["entity_id"],
            accepted["publication_id"],
            accepted["bot_uuid"],
            accepted["baas_publish_id"],
        ),
        (_BOT, _ENTITY, pub.id, _BOT_UUID, _BAAS_PUBLISH_ID),
    )
    e2e_recorder.expect(
        "capacity accounting matches",
        (
            accepted["target_count"],
            accepted["per_instance_cpu"],
            accepted["cpu_source"],
            accepted["required_cpu"],
            accepted["capacity_cpu"],
        ),
        (4, 8, "bot_config", 32, 32),
    )
    bot_after = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    sbc = bot_after["ext"]["service_bot_config"]
    e2e_recorder.expect(
        "device_count updated while preserving sibling config",
        (
            sbc["device_count"],
            sbc["cpu"],
            sbc["memory"],
            sbc["disk"],
            sbc["should_approval"],
        ),
        (4, "8", "16", "100", True),
    )
