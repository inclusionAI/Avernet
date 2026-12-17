"""Product ingress-owned candidate hook for a trusted initiator Bot's Space."""

from collections import Counter
from dataclasses import dataclass

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.runtime_logging import (
    runtime_event,
    runtime_failure,
)
from agentclaw.community.core.task.task_center.duty_candidate_catalog import (
    is_duty_name,
    task_duty_names,
)

INITIATOR_BOT_SPACE_CANDIDATE_HOOK = "initiator_bot_space_candidates"
TASK_BUSINESS_CANDIDATE_HOOK = "task_business_candidates"


@dataclass(frozen=True)
class ProductHookGrant:
    # This is a grant for an ingress, not a property of the hook implementation.
    caller: str
    repository_workers: bool = False


# Explicit exposure is separate from installing a resolver for durable reloads.
# Never expose public, internal Todo or static scopes through a client selector.
PRODUCT_HOOK_GRANTS = {
    TASK_BUSINESS_CANDIDATE_HOOK: ProductHookGrant(
        "product-runtime-ingress", repository_workers=True
    ),
}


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

    def resolve_target(self, reference, selector, scope):
        if scope.kind != "allowlist":
            raise Invalid("initial target requires a bounded Space")
        if "bot_id" in selector:
            if selector["bot_id"] in scope.bot_ids:
                return selector["bot_id"]
            raise Invalid("target unavailable or ambiguous")
        bot_id, entity_id = _split_bot_uuid(reference)
        initiator = self.bots.get_by_id_and_entity(bot_id, entity_id)
        if not initiator or initiator.get("status") != "ACTIVE" or not _space_id(initiator):
            raise Invalid("initiator Space unavailable")
        name = selector["bot_name"]
        total, rows = self.bots.list_by_conditions(
            space_id=_space_id(initiator), status="ACTIVE", bot_name=name,
            page=1, page_size=200,
        )
        if total != len(rows):
            raise Invalid("incomplete target lookup; use a complete Bot ID")
        matches = [
            f"{row['bot_id']}:{row['entity_id']}" for row in rows
            if row.get("bot_name") == name
            and f"{row['bot_id']}:{row['entity_id']}" in scope.bot_ids
        ]
        if len(matches) != 1:
            raise Invalid("target unavailable or ambiguous")
        return matches[0]


class TaskCandidateScopeHook:
    """Restrict an admission-approved Bot reference to its live duty Space.

    The reference is the authorized entrant, not the shared ingress actor.
    New-work admission is separate so durable bindings survive rollout shutdown.
    """

    def __init__(self, bots: BotRepository, environment: str):
        self.space = InitiatorBotSpaceCandidateScopeHook(bots)
        self.environment = environment

    def _directory(self) -> dict[str, str]:
        names = task_duty_names(self.environment)
        if not names:
            raise Invalid("task duty directory is unavailable")
        return names

    def resolve(
        self, reference: str, *, initiator_type: str, initiator_id: str
    ) -> CandidateScope:
        names = self._directory()
        allowed = self.space.resolve(
            reference, initiator_type=initiator_type, initiator_id=initiator_id
        )
        if allowed.kind != "allowlist":
            raise Invalid("task requires an authorized Space")
        ids = (names.keys() | {reference}).intersection(allowed.bot_ids)
        if not ids:
            raise Invalid("empty task candidate scope")
        return CandidateScope("allowlist", tuple(sorted(ids)))

    def resolve_target(
        self, reference: str, selector: dict[str, str], scope: CandidateScope
    ) -> str:
        if (
            scope.kind != "allowlist"
            or type(selector) is not dict
            or len(selector) != 1
        ):
            raise Invalid("invalid task target")
        key, value = next(iter(selector.items()))
        if (
            key not in ("bot_id", "bot_name")
            or type(value) is not str
            or not value.strip()
        ):
            raise Invalid("invalid task target")
        names = self._directory()
        bot_id, entity_id = _split_bot_uuid(reference)
        if key == "bot_id":
            if value in scope.bot_ids and (value == reference or value in names):
                return value
            raise Invalid("task target unavailable or ambiguous")
        if reference in scope.bot_ids and reference not in names:
            entrant = self.space.bots.get_by_id_and_entity(bot_id, entity_id)
            if (
                not entrant
                or entrant.get("status") != "ACTIVE"
                or not _space_id(entrant)
            ):
                raise Invalid("task initiator is unavailable")
            if entrant.get("bot_name") == value:
                if is_duty_name(value):
                    raise Invalid("task target unavailable or ambiguous")
                return reference
        matches = [
            uuid
            for uuid, name in names.items()
            if uuid in scope.bot_ids and name == value
        ]
        if len(matches) != 1:
            raise Invalid("task target unavailable or ambiguous")
        return matches[0]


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
