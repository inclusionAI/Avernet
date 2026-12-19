"""Collaborative edit locks; existing service API names remain compatible."""

from __future__ import annotations

from typing import Any

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_collaborator.collaboration_scope import is_team_personal_collaboration
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.bot_collaborator.collaborator_lock_service_protocol import (
    CollaboratorLockServiceProtocol,
)
from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import (
    CollaboratorServiceProtocol,
)
from agentclaw.community.core.bot_collaborator.protocols import (
    resolve_operable_permission_level,
    resolve_explicit_permission_level,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.bot_management.errors import BotAddressNotFoundError
from agentclaw.community.core.service_bot.errors import (
    ServicePublicationNotFoundError,
    ServicePublicationUnsupportedError,
)
from agentclaw.community.core.service_bot.service_edit_lock_service_protocol import (
    ServiceEditLockInfo,
    ServiceEditLockServiceProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env


class ServiceEditLockService(ServiceEditLockServiceProtocol):
    """Resolve and authorize edit locks without constructing publication flow."""

    def __init__(
        self,
        *,
        bot_repo: BotRepository,
        collaborator_service: CollaboratorServiceProtocol,
        lock_service: CollaboratorLockServiceProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> None:
        self._space_access = space_access
        self._bot_repo = bot_repo
        self._collaborator_service = collaborator_service
        self._lock_service = lock_service

    def _resolve_bot(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
        require_editor: bool = False,
    ) -> dict[str, Any]:
        try:
            bot = dict(BotAddressResolver(self._bot_repo).resolve(
                bot_id=bot_id, legacy_owner_id=owner_id,
            ).bot)
        except BotAddressNotFoundError as exc:
            raise ServicePublicationNotFoundError("bot not found") from exc

        level = resolve_operable_permission_level(
            self._collaborator_service,
            bot=bot,
            user_id=actor_id,
            owner_id=str(bot["owner_id"]),
            env=get_current_env(),
        )
        if level < PermissionLevel.MEMBER:
            # COSEC: mask authorization failures to prevent Bot-ID probing.
            raise ServicePublicationNotFoundError("bot not found")
        if bot.get("bot_type") != "service" and not is_team_personal_collaboration(
            bot, self._space_access
        ):
            raise ServicePublicationUnsupportedError("bot does not support shared edit locks")
        if require_editor and resolve_explicit_permission_level(
            self._collaborator_service, bot=bot, user_id=actor_id,
            owner_id=str(bot["owner_id"]), env=get_current_env(),
        ) < PermissionLevel.MEMBER:
            raise ServicePublicationNotFoundError("bot not found")
        return bot

    def _lock_info(
        self,
        bot: dict[str, Any],
        *,
        actor_id: str,
    ) -> ServiceEditLockInfo:
        info = self._lock_service.get_lock_info(
            bot["bot_id"], bot["owner_id"], actor_id
        )
        return ServiceEditLockInfo(
            lock=info.lock,
            holder_name=info.holder_name,
            has_collaborators=info.has_collaborators,
            is_owner=info.is_owner,
            need_lock=info.has_collaborators,
            can_edit=resolve_explicit_permission_level(
                self._collaborator_service, bot=bot, user_id=actor_id,
                owner_id=str(bot["owner_id"]), env=get_current_env(),
            ) >= PermissionLevel.MEMBER,
        )

    def get_lock(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> ServiceEditLockInfo:
        bot = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id)
        return self._lock_info(bot, actor_id=actor_id)

    def _has_collaborators(
        self,
        bot: dict[str, Any],
        *,
        actor_id: str,
    ) -> bool:
        return self._lock_info(bot, actor_id=actor_id).has_collaborators

    def acquire_lock(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> Any:
        bot = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id, require_editor=True)
        if not self._has_collaborators(bot, actor_id=actor_id):
            return None
        return self._lock_service.acquire_lock(bot_id, bot["owner_id"], actor_id)

    def release_lock(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> bool:
        bot = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id, require_editor=True)
        return bool(
            self._lock_service.release_lock(
                bot_id,
                bot["owner_id"],
                actor_id,
                False,
            )
        )

    def steal_lock(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> Any:
        bot = self._resolve_bot(bot_id, actor_id=actor_id, owner_id=owner_id, require_editor=True)
        if not self._has_collaborators(bot, actor_id=actor_id):
            return None
        return self._lock_service.steal_lock(bot_id, bot["owner_id"], actor_id)
