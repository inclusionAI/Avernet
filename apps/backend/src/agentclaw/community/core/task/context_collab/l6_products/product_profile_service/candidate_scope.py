"""Product ingress-owned candidate hook for a trusted initiator Bot's Space."""

from collections import Counter

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.runtime_logging import (
    runtime_event,
    runtime_failure,
)

INITIATOR_BOT_SPACE_CANDIDATE_HOOK = "initiator_bot_space_candidates"


class InitiatorBotSpaceCandidateScopeHook:
    """Resolve live candidates from a trusted initiator Bot's Space.

    A Bot outside any Space returns the public pool. A Space-owned Bot returns
    only complete, live Bot-degree candidates in that Space. Resolution errors
    never widen to public discovery.
    """

    def __init__(self, bots: BotRepository):
        self.bots = bots

    def resolve(
        self, reference: str, *, initiator_type: str, initiator_id: str
    ) -> CandidateScope:
        bot_id, entity_id = _split_bot_uuid(reference)
        bot = self.bots.get_by_id_and_entity(bot_id, entity_id)
        if type(bot) is not dict or bot.get("status") != "ACTIVE":
            raise Invalid("active initiator Bot is required for Space candidates")
        space_id = _space_id(bot)
        if space_id is None:
            return CandidateScope("public")

        rejected = Counter()
        eligible, seen, page, fetched = [], set(), 1, 0
        while True:
            total, rows = self.bots.list_by_conditions(
                space_id=space_id,
                status="ACTIVE",
                page=page,
                page_size=200,
            )
            if not rows and fetched < total:
                runtime_failure(
                    "dsl.initiator_space.unavailable",
                    reason="incomplete_candidate_listing",
                )
                raise Invalid("incomplete initiator Space candidate listing")
            for row in rows:
                row_id = row.get("id")
                if row_id in seen:
                    runtime_failure(
                        "dsl.initiator_space.unavailable",
                        reason="unstable_candidate_listing",
                    )
                    raise Invalid("unstable initiator Space candidate listing")
                seen.add(row_id)
                bot = row.get("bot_id")
                entity = row.get("entity_id")
                if (
                    type(bot) is not str
                    or not bot.strip()
                    or type(entity) is not str
                    or not entity.strip()
                ):
                    rejected["bot_identity_unavailable"] += 1
                    continue
                eligible.append(f"{bot}:{entity}")
            fetched += len(rows)
            if fetched >= total:
                break
            page += 1

        # The Host still performs the authoritative identity, skill and runtime
        # readiness checks for every selected Bot.
        scope = CandidateScope("allowlist", tuple(sorted(set(eligible))))
        for reason, count in sorted(rejected.items()):
            runtime_event(
                "dsl.initiator_space.excluded", reason=reason, rejected_count=count
            )
        runtime_event(
            "dsl.initiator_space.summary",
            candidate_count=fetched,
            eligible_count=len(scope.bot_ids),
            rejected_count=sum(rejected.values()),
        )
        return scope


def _split_bot_uuid(reference: str) -> tuple[str, str]:
    if type(reference) is not str or len(reference) > 256:
        raise Invalid("initiator Bot UUID is invalid")
    bot_id, separator, entity_id = reference.partition(":")
    if not separator or not bot_id.strip() or not entity_id.strip():
        raise Invalid("initiator Bot UUID is invalid")
    return bot_id, entity_id


def _space_id(bot: dict) -> str | None:
    value = bot.get("space_id")
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        return None
    return normalized
