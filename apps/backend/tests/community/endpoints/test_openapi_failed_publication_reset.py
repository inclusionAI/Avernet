"""Real repository-backed failed-publication reset through the public HTTP seam."""

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from tests.community.endpoints.test_openapi_service_publications import _HEADERS, _seed_verifier
from tests.community.framework import CaseInput, ExpectSuccess, ExpectError, endpoint_test
from agentclaw.community.utils.env_utils import get_current_env

_BOT = "reset-failed-bot"
_ENTITY = "reset-entity"
_ACTOR = "lifecycle-owner"
_PATH = "/openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft"


def seed_failed(world, *, second_entity=True):
    _seed_verifier(world)
    bots = world.get(BotRepository)
    # One Owner can have two entities with the same Bot id and publication version.
    addresses = [(_ENTITY, _ACTOR), ("other-entity", _ACTOR)] if second_entity else [(_ENTITY, _ACTOR)]
    for entity, owner in addresses:
        bot = bots.insert({
            "bot_id": _BOT, "bot_name": "Reset Bot", "owner_id": owner,
            "entity_id": entity, "entity_type": "user", "creator_id": owner,
            "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw",
        })
        world.get(BotPublishRepositoryProtocol).insert({
            "source_bot_pk": bot["id"], "source_bot_id": _BOT,
            "publish_bot_id": _BOT + "-" + entity, "name": "Reset publication",
            "owner_id": owner, "permission_owner": owner, "status": "failed", "version": 3,
            "ext": {"source_status": "building", "preserved": {"value": True}},
        })


def assert_stored_reset(_response, world):
    bots = world.get(BotRepository)
    repo = world.get(BotPublishRepositoryProtocol)
    target = bots.get_by_id_and_entity(_BOT, _ENTITY)
    other = bots.get_by_id_and_entity(_BOT, "other-entity")
    updated = repo.get_by_source_bot_and_version(target["id"], 3, get_current_env())
    untouched = repo.get_by_source_bot_and_version(other["id"], 3, get_current_env())
    assert updated.status == "draft"
    assert updated.ext == {"source_status": "", "preserved": {"value": True}}
    assert untouched.status == "failed"
    assert untouched.ext["source_status"] == "building"


endpoint_test(
    method="POST", path=_PATH, scenario="happy_exact_entity_version",
    input=CaseInput(path_params={"bot_id": _BOT},
                    query_params={"user_id": _ACTOR, "entity_id": _ENTITY},
                    headers=_HEADERS, json_body={"version": 3}),
    seed=seed_failed,
    expect=ExpectSuccess(status=200, json_contains={"data": {"bot_id": _BOT, "version": 3, "status": "draft", "internal_status": "draft"}}),
    extra_assertions=[assert_stored_reset],
)(lambda: None)

endpoint_test(
    method="POST", path=_PATH, scenario="error_unknown_version",
    input=CaseInput(path_params={"bot_id": _BOT},
                    query_params={"user_id": _ACTOR, "entity_id": _ENTITY},
                    headers=_HEADERS, json_body={"version": 99}),
    seed=seed_failed, expect=ExpectError(status=404, json_contains={"data": None}),
)(lambda: None)
