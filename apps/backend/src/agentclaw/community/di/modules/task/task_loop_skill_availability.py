"""DI adapter resolving Bot task-loop skill availability from SkillCenter."""

from __future__ import annotations

from typing import Any

from injector import Injector

from agentclaw.community.core.task.task_runner.client.ports import (
    TASK_LOOP_CANDIDATE_PATHS,
    TaskLoopSkillAvailabilityPort,
    TaskLoopSkillStatus,
)


class BotCapabilityTaskLoopSkillAvailability(TaskLoopSkillAvailabilityPort):
    """Check SkillCenter active skills for a Bot without cross-domain imports in core/task."""

    def __init__(self, bot_service: Any, capabilities: Any) -> None:
        self._bot_svc = bot_service
        self._capabilities = capabilities

    def check_task_loop_skill(
        self, *, bot_id: str, owner_id: str | None = None
    ) -> TaskLoopSkillStatus | None:
        page = self._bot_svc.list_bots_by_conditions(
            bot_ids=[bot_id],
            page=1,
            page_size=20 if owner_id else 2,
        )
        items = [
            item
            for item in ((page or {}).get("items") or [])
            if isinstance(item, dict)
            and str(item.get("bot_id") or "").strip() == bot_id
        ]
        if owner_id:
            matches = [
                item
                for item in items
                if str(item.get("entity_id") or "").strip() == owner_id
                or str(item.get("owner_id") or "").strip() == owner_id
            ]
        else:
            total_raw = (page or {}).get("total")
            total = int(total_raw) if total_raw is not None else len(items)
            matches = items if len(items) == 1 and total == 1 else []
        if len(matches) != 1:
            return None
        target_bot = matches[0]
        assets = self._capabilities.active_skill_assets(
            bot_id=str(target_bot["bot_id"]),
            owner_id=str(
                target_bot.get("owner_id") or target_bot.get("entity_id") or ""
            ),
            bot=target_bot,
        )
        installed = any(
            str(getattr(asset, "name", "") or "").strip() == "task-loop"
            for asset in (assets or ())
        )
        return TaskLoopSkillStatus(
            installed=installed,
            candidate_paths=TASK_LOOP_CANDIDATE_PATHS,
        )


def build_task_loop_skill_availability(
    bot_service: Any, injector: Injector
) -> TaskLoopSkillAvailabilityPort | None:
    """Resolve optional SkillCenter reader from DI; return None in lightweight setups."""
    try:
        from agentclaw.community.core.skill_center.capability_state_contract import (
            BotCapabilityStateReaderProtocol,
        )

        capability_reader = injector.get(BotCapabilityStateReaderProtocol)
        return BotCapabilityTaskLoopSkillAvailability(bot_service, capability_reader)
    except Exception:  # noqa: BLE001 lightweight test DI without skill_center
        return None
