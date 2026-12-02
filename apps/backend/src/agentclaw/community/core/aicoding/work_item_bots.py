"""List the Coding bots eligible for the user-level work-items snapshot."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any, Protocol, runtime_checkable

from injector import inject

from agentclaw.community.core.engine_runtime.stage import (
    EngineStageNotLiveError,
    published_stage_record,
    STAGE_ONLINE,
)
from agentclaw.community.core.devices.services.device_context import (
    DeviceNotBoundError,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository,
    CollaboratorRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()

_WORK_ITEM_BOT_PAGE_SIZE = 100
_AICODING_ENGINES = {"aicoding", "applicationcoding"}
_NORMAL_CLAUDE_CODE_TEMPLATES = {"normal", "normalcc"}
_LEGACY_CODING_TEMPLATES = {"personalcoding", "applicationcoding"}
_SERVICE_BOT_TYPE = "service"


@dataclass(frozen=True)
class WorkItemsOnlineTarget:
    """The current successful online publication selected during enumeration."""

    publish_id: int
    binding_id: int


@dataclass(frozen=True)
class WorkItemsBotTarget:
    """A Coding bot that may have a user-visible DevFlow session.

    ``draft_binding_id`` is only the Bot row's draft binding. Service bots also
    carry an ``online_target`` from the batched publish-record selection; they
    must never fall back to their draft binding.
    """

    bot_id: str
    bot_name: str
    owner_id: str
    bot_pk: int = 0
    bot_type: str = "personal"
    draft_binding_id: int = 0
    online_target: WorkItemsOnlineTarget | None = None


@runtime_checkable
class WorkItemsBotLister(Protocol):
    """Service API for owner + collaborator Coding-bot enumeration."""

    def enumerate_bot_targets(self, user_id: str) -> list[WorkItemsBotTarget]: ...

    def select_online_targets(
        self, targets: list[WorkItemsBotTarget]
    ) -> list[WorkItemsBotTarget]: ...

    def list_bot_targets(self, user_id: str) -> list[WorkItemsBotTarget]:
        """Convenience composition retained for callers outside the hot path."""
        return self.select_online_targets(self.enumerate_bot_targets(user_id))


def is_coding_session_list_bot(bot: dict[str, Any] | None) -> bool:
    """Mirror the frontend ``aicodingSessionList`` predicate server-side.

    The important distinction from notify is that a bare ``claude_code`` bot is
    not enough: only Coding templates and explicitly aix-capable dynamic
    templates may be probed with ``/api/aicoding/sessions``.
    """

    if not bot:
        return False

    engine_values: list[str] = []
    active_engine = str(bot.get("active_engine") or "").strip().lower()
    if active_engine:
        engine_values.append(active_engine)
    raw_engine_types = bot.get("engine_types")
    if isinstance(raw_engine_types, list):
        engine_values.extend(
            str(value).strip().lower() for value in raw_engine_types if value
        )
    engine_value = engine_values[0] if engine_values else ""

    template_type = str(bot.get("template_type") or "").strip().lower()
    template_config = _template_config(bot)
    migrated = _is_migrated_legacy_coding(template_config, template_type, engine_value)
    capabilities_declared = _template_capabilities_declared(template_config)
    aix_enabled = _aix_capability_enabled(template_config)

    if engine_value in _AICODING_ENGINES:
        return not migrated or aix_enabled

    if engine_value != "claude_code":
        return False
    if not template_type or template_type in _NORMAL_CLAUDE_CODE_TEMPLATES:
        return False
    if template_type in _LEGACY_CODING_TEMPLATES:
        return not migrated or aix_enabled
    # Dynamic Agent Coding templates (architect/generalCC/...) match the frontend:
    # without a template_config, or without a declared capabilities node, they inherit
    # the personal Agent Coding layout; once capabilities are declared, aix is strict.
    return not capabilities_declared or aix_enabled


class RepositoryWorkItemsBotLister:
    """Enumerate reachable Coding bots and select service online publications.

    Enumeration is split from online selection so the aggregate service can time
    and offload each database phase independently. Collaborator rows are read
    by immutable Bot primary keys in one query, avoiding a per-record Bot lookup.
    """

    @inject
    def __init__(
        self,
        bot_repository: BotRepository,
        collaborator_repository: CollaboratorRepositoryProtocol,
        publish_repository: BotPublishRepositoryProtocol,
    ) -> None:
        self._bot_repository = bot_repository
        self._collaborator_repository = collaborator_repository
        self._publish_repository = publish_repository

    def list_bot_targets(self, user_id: str) -> list[WorkItemsBotTarget]:
        return self.select_online_targets(self.enumerate_bot_targets(user_id))

    def enumerate_bot_targets(self, user_id: str) -> list[WorkItemsBotTarget]:
        targets: list[WorkItemsBotTarget] = []
        seen: set[tuple[str, str]] = set()

        for bot in self._list_all_owned_bots(user_id):
            target = self._target_from_bot(bot, user_id)
            if target and (target.bot_id, target.owner_id) not in seen:
                targets.append(target)
                seen.add((target.bot_id, target.owner_id))

        targets.extend(self._collaborator_targets(user_id, seen))
        targets.sort(key=lambda target: (target.bot_id, target.owner_id))
        if len(targets) > 40:
            logger.info(
                "[work_items_bot_lister] user=%s targets=%s",
                user_id,
                len(targets),
            )
        return targets

    def select_online_targets(
        self, targets: list[WorkItemsBotTarget]
    ) -> list[WorkItemsBotTarget]:
        service_pks = sorted(
            {
                target.bot_pk
                for target in targets
                if target.bot_type == _SERVICE_BOT_TYPE and target.bot_pk > 0
            }
        )
        if not service_pks:
            return targets

        env = get_current_env()
        records = self._publish_repository.list_by_source_bots(
            service_pks, env, resolve_artifacts=False
        )
        records_by_pk: dict[int, list[Any]] = {}
        for record in records:
            records_by_pk.setdefault(int(record.source_bot_pk), []).append(record)
        for values in records_by_pk.values():
            values.sort(
                key=lambda record: (
                    record.gmt_create,
                    record.id,
                ),
                reverse=True,
            )

        selected: list[WorkItemsBotTarget] = []
        for target in targets:
            if target.bot_type != _SERVICE_BOT_TYPE or target.bot_pk <= 0:
                selected.append(target)
                continue
            try:
                record, binding_id = published_stage_record(
                    records_by_pk.get(target.bot_pk, []),
                    bot_id=target.bot_id,
                    stage=STAGE_ONLINE,
                    env=env,
                    binding_is_active=lambda _binding_id: True,
                )
                selected.append(
                    replace(
                        target,
                        online_target=WorkItemsOnlineTarget(
                            publish_id=int(record.id),
                            binding_id=int(binding_id),
                        ),
                    )
                )
            except (EngineStageNotLiveError, DeviceNotBoundError, ValueError, TypeError):
                logger.warning(
                    "[work_items_bot_lister] no online target "
                    "bot=%s owner=%s bot_pk=%s",
                    target.bot_id,
                    target.owner_id,
                    target.bot_pk,
                )
                selected.append(target)
        return selected

    def _collaborator_targets(
        self, user_id: str, seen: set[tuple[str, str]]
    ) -> list[WorkItemsBotTarget]:
        collaborators = self._collaborator_repository.list_by_user(
            user_id, get_current_env()
        )
        collaborator_by_pk: dict[int, Any] = {}
        for record in collaborators:
            bot_pk = int(getattr(record, "bot_pk", 0) or 0)
            if bot_pk > 0:
                collaborator_by_pk.setdefault(bot_pk, record)

        if not collaborator_by_pk:
            return []

        bots = self._bot_repository.get_live_bots_by_pks(
            list(collaborator_by_pk.keys())
        )
        targets: list[WorkItemsBotTarget] = []
        for bot in bots:
            bot_pk = int(bot.get("id") or 0)
            record = collaborator_by_pk.get(bot_pk)
            if record is None:
                continue
            expected_bot_id = str(getattr(record, "bot_id", "") or "")
            expected_owner_id = str(getattr(record, "owner_id", "") or "")
            if str(bot.get("bot_id") or "") != expected_bot_id:
                continue
            if str(bot.get("owner_id") or "") != expected_owner_id:
                continue
            target = self._target_from_bot(bot, expected_owner_id)
            if target and (target.bot_id, target.owner_id) not in seen:
                targets.append(target)
                seen.add((target.bot_id, target.owner_id))
        return targets

    def _list_all_owned_bots(self, owner_id: str) -> list[dict[str, Any]]:
        bots: list[dict[str, Any]] = []
        page = 1
        while True:
            total, page_bots = self._bot_repository.list_by_owner(
                owner_id, page=page, page_size=_WORK_ITEM_BOT_PAGE_SIZE
            )
            bots.extend(page_bots)
            if not page_bots or len(bots) >= total:
                break
            page += 1
        return bots

    def _target_from_bot(
        self, bot: dict[str, Any] | None, owner_id: str
    ) -> WorkItemsBotTarget | None:
        if not is_coding_session_list_bot(bot):
            return None
        bot_id = str(bot.get("bot_id") or "")
        if not bot_id:
            return None
        try:
            bot_pk = int(bot.get("id") or 0)
            draft_binding_id = int(bot.get("binding_id") or 0)
        except (TypeError, ValueError):
            bot_pk = 0
            draft_binding_id = 0
        return WorkItemsBotTarget(
            bot_id=bot_id,
            bot_name=str(bot.get("bot_name") or bot_id),
            owner_id=owner_id,
            bot_pk=bot_pk,
            bot_type=str(bot.get("bot_type") or "personal"),
            draft_binding_id=draft_binding_id,
        )


def _template_config(bot: dict[str, Any]) -> dict[str, Any] | None:
    value = bot.get("template_config")
    if value is None:
        ext = bot.get("ext")
        if isinstance(ext, str):
            try:
                value = json.loads(ext).get("template_config")
            except (TypeError, ValueError, AttributeError):
                return None
        else:
            value = ext.get("template_config") if isinstance(ext, dict) else None
    return value if isinstance(value, dict) else None


def _is_migrated_legacy_coding(
    config: dict[str, Any] | None, template_type: str, engine_value: str
) -> bool:
    if config is None:
        return False
    migration = config.get("legacy_template_migration")
    return (
        bool(template_type)
        and template_type in _LEGACY_CODING_TEMPLATES
        and isinstance(migration, dict)
        and migration.get("version") == 1
        and bool(config.get("template_uid"))
        and str(config.get("template_key") or "").strip().lower() == template_type
        and engine_value in _AICODING_ENGINES | {"claude_code"}
    )


def _template_capabilities_declared(config: dict[str, Any] | None) -> bool:
    return config is not None and "capabilities" in config


def _aix_capability_enabled(config: dict[str, Any] | None) -> bool:
    capabilities = config.get("capabilities") if config is not None else None
    return isinstance(capabilities, dict) and capabilities.get("aix") is True
