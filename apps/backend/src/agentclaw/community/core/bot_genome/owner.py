"""Resolve the acting owner without changing the Genome's storage address."""

from agentclaw.community.core.bot_genome.models import BotRef
from agentclaw.community.core.repository.protocols.bot import BotRepository


def current_owner_id(bot: BotRef, bots: BotRepository | None) -> str:
    if bots is not None:
        record = bots.get_by_id_and_entity(bot.bot_id, bot.entity_id)
        if record and record.get("owner_id"):
            return str(record["owner_id"])
    return bot.owner_id
