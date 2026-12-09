"""SkillSet CLI member operations through the canonical capability flow."""

import asyncio

from agentclaw.community.core.acli_clis.errors import (
    AcliEngineUnsupportedError,
    AcliMarketUnavailableError,
    CliMarketEntryNotFoundError,
)
from agentclaw.community.core.mcp.services.cli_defaults import ACLI_ENGINES, cli_set_scope, default_cli_items
from agentclaw.community.core.mcp.services.cli_passport_scope import (
    inherited_identity_source,
    require_inherited_cli_grants,
)
from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError
from agentclaw.community.core.skill_center.runtime_projection_contract import ProjectionScope


class SkillSetCliCommands:
    def list_clis(self, *, bot_id: str, owner_id: str, user_id: str, set_id: str) -> list[dict]:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        return self._list_clis(bot=bot, set_id=set_id)

    def _list_clis(self, *, bot: dict, set_id: str) -> list[dict]:
        return self._repository.list_set_clis(
            scope=cli_set_scope(bot), set_id=set_id, default_items=default_cli_items(bot),
        )

    async def put_cli(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str, cli_code: str,
    ) -> dict:
        bot = self._bot_for_cli_write(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        return await self._change_cli(bot, user_id, set_id, cli_code, present=True)

    async def remove_cli(
        self, *, bot_id: str, owner_id: str, user_id: str, set_id: str, cli_code: str,
    ) -> dict:
        bot = self._bot_for_cli_write(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        return await self._change_cli(bot, user_id, set_id, cli_code, present=False)

    def _bot_for_cli_write(self, *, bot_id: str, owner_id: str, user_id: str) -> dict:
        bot = self._bot(bot_id=bot_id, owner_id=owner_id, user_id=user_id)
        if bot.get("active_engine") not in ACLI_ENGINES:
            raise AcliEngineUnsupportedError
        return bot

    async def legacy_exclude_cli(
        self, *, bot_id: str, owner_id: str, actor_id: str, set_id: str, cli_code: str,
    ) -> dict:
        bot = self._legacy_bot(bot_id=bot_id, owner_id=owner_id, actor_id=actor_id)
        if not self._target_set(bot=bot, bot_id=bot_id, set_id=set_id)["is_default"]:
            raise SkillSetControlPlaneConflictError("RESOURCE_MANAGED_BY_PLATFORM_POLICY")
        return await self._change_cli(bot, actor_id, set_id, cli_code, present=False)

    async def _cli_activation_options(self, bot: dict, set_id: str, actor_id: str) -> dict:
        if self._cli_delivery is None:
            return {}
        online = bool(self._list_clis(bot=bot, set_id=set_id))
        if online:
            await self._cli_delivery.probe_draft(bot)
        return {"cli_signal": self._cli_delivery.signal(bot, actor_id), "cli_online": online}

    async def _change_cli(self, bot: dict, actor_id: str, set_id: str, cli_code: str, *, present: bool) -> dict:
        scope = cli_set_scope(bot)
        if present and inherited_identity_source(bot) is not None:
            await asyncio.to_thread(
                require_inherited_cli_grants, self._passport, self._bot_repo,
                bot=bot, items=[{"cli_code": cli_code}],
            )
        cli_options = {}
        if self._cli_delivery is not None and scope.engine_type in ACLI_ENGINES:
            await self._cli_delivery.probe_draft(bot)
            cli_options["cli_signal"] = self._cli_delivery.signal(bot, actor_id)
        metadata = {}
        if present and self._cli_market is not None:
            try:
                entry = await self._cli_market.get_detail(cli_code)
            except (AcliMarketUnavailableError, CliMarketEntryNotFoundError):
                pass  # Display metadata is optional.
            else:
                metadata = {
                    "name": entry.name[:256],
                    "command": entry.command[:256],
                    "description": entry.description,
                    "icon": entry.icon,
                }
        return await self._mutate(
            bot=bot, bot_id=scope.bot_id, actor_id=actor_id,
            action="skill_set_add_cli" if present else "skill_set_remove_cli",
            runtime_required=False, scope=ProjectionScope(),
            mutation=lambda: self._repository.mutate_set_cli(
                scope=scope, set_id=set_id, cli_code=cli_code, present=present,
                user_id=actor_id, metadata=metadata, **cli_options,
            ),
        )
