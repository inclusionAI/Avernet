"""Metadata-only selection for explicit Notify queries; legacy lists stay separate."""
from dataclasses import dataclass

from injector import inject

from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.notify.constants import NOTIFY_SUPPORTED_ENGINES
from agentclaw.community.core.notify.protocol import NotifyTarget
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository
from agentclaw.community.utils.env_utils import get_current_env


@dataclass(frozen=True)
class NotifyBotPage:
    targets: list[NotifyTarget]
    total: int


class NotifyBotSelection:
    @inject
    def __init__(self, bot_repo: BotRepository, binding_repo: DeviceBindingRepository) -> None:
        self._selection_bots = bot_repo
        self._selection_bindings = binding_repo

    def select_bot_page(self, user_id: str, bot_page: int, bot_page_size: int) -> NotifyBotPage:
        if bot_page < 1 or not 1 <= bot_page_size <= 20:
            raise ValueError("Invalid Bot page")
        bots = self._selection_bots.list_for_bot_pagination(user_id)
        targets = self._eligible_targets(bots)
        start = (bot_page - 1) * bot_page_size
        return NotifyBotPage(targets[start:start + bot_page_size], len(targets))

    def select_bot(self, user_id: str, bot_id: str, owner_id: str | None = None) -> list[NotifyTarget]:
        bots = self._selection_bots.list_for_bot_pagination(
            user_id, bot_id=bot_id, owner_id=owner_id,
        )
        if not bots:
            raise PermissionError("Bot not found or not authorized")
        # A bare bot_id can address the same business id under different owners.
        # Owner identity must stay unambiguous even when one namesake is not
        # notification-capable; otherwise the caller could be routed to the
        # wrong Bot after static filtering.
        if len({bot["owner_id"] for bot in bots}) > 1:
            raise BotLookupAmbiguousError("Ambiguous Notify Bot locator")
        targets = self._eligible_targets(bots)
        if len(targets) > 1:
            raise BotLookupAmbiguousError("Ambiguous Notify Bot locator")
        return targets

    def _eligible_targets(self, bots: list[dict]) -> list[NotifyTarget]:
        # Static eligibility comes first: an unsupported namesake must not make
        # the remaining notification-capable Bot unusable.
        supported = [
            bot for bot in bots
            if str(bot.get("active_engine") or "").strip().lower()
            in NOTIFY_SUPPORTED_ENGINES
        ]
        if not supported:
            return []

        # Batch-resolve bindings for every candidate so computing `total` does
        # not turn into one metadata query per Bot. Eligibility still uses the
        # same ACTIVE + current env + staff-binding rules as before.
        binding_ids = [
            bot["binding_id"] for bot in supported
            if bot.get("binding_id") is not None
        ]
        bindings_by_id = {}
        if binding_ids:
            bindings_by_id = {
                binding.id: binding
                for binding in self._selection_bindings.get_by_ids(binding_ids)
            }
        env = get_current_env()
        targets: list[NotifyTarget] = []
        identities: set[tuple[str, str]] = set()
        for bot in supported:
            binding = bindings_by_id.get(bot.get("binding_id"))
            if (binding is None or binding.status != "ACTIVE"
                    or binding.env != env or binding.entity_type != "staff"):
                continue
            sandbox = (binding.device_props or {}).get("sandbox_id") or binding.device_id
            if not sandbox:
                continue
            # Only runtime-eligible rows participate in locator ambiguity: two
            # supported rows still become unambiguous if only one has a usable
            # binding. Two usable rows sharing owner+bot remain genuinely
            # ambiguous because DeviceContextResolver addresses (bot_id, owner).
            key = (bot["owner_id"], bot["bot_id"])
            if key in identities:
                raise BotLookupAmbiguousError("Ambiguous Notify Bot locator")
            identities.add(key)
            targets.append(NotifyTarget(
                bot_id=bot["bot_id"], owner_id=bot["owner_id"],
                bot_name=str(bot.get("bot_name") or bot["bot_id"]), sandbox_id=str(sandbox),
            ))
        return targets
