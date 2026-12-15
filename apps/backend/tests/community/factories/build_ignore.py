"""Offline service Bot used by public build-rule persistence tests."""
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.build_ignore import BuildIgnoreRepositoryProtocol
from tests.community.factories.access import make_staff_user

BOT, OWNER, ENTITY = "build-rules-bot", "build-rules-owner", "build-rules-entity"


def seed_build_ignore(world, *, paths=()):
    make_staff_user(world, user_id=OWNER)
    world.get(BotRepository).insert({
        "bot_id": BOT, "bot_name": "Build Rules Bot", "owner_id": OWNER, "owner_name": "Owner",
        "entity_id": ENTITY, "entity_type": "staff", "creator_id": OWNER,
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw",
    })
    for path in paths:
        world.get(BuildIgnoreRepositoryProtocol).change(
            env="dev", bot_id=BOT, entity_id=ENTITY, engine_type="openclaw",
            operation="add", path=path, modifier=OWNER,
        )
