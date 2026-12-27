"""Serialize lifecycle mutations for one independent Caller across workers."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from typing import Any

from agentclaw.community.core.expert_chat.errors import BotNotFoundError, ConnectionError
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()
_LOCK_TTL = 1800
_ACTIVE_LEASE: ContextVar[tuple[str, str, str, str] | None] = ContextVar("caller_lifecycle_lease", default=None)


class CallerLifecycleMixin:
    @contextmanager
    def _caller_lifecycle_lock(self, user_id: str, bot_id: str, owner_id: str) -> Iterator[bool]:
        # The instance ledger addresses Bots by immutable entity, including after
        # owner transfer. Match the ledger unique key; hash to fit the existing
        # restart-lock schema and keep it separate from Bot management locks.
        bot = self._find_chat_bot(bot_id, owner_id)
        entity_id = str(bot["entity_id"]) if bot and bot.get("entity_id") else owner_id
        scope = json.dumps([entity_id, bot_id, user_id])
        key = (get_current_env(), "__caller_lifecycle__", sha256(scope.encode()).hexdigest())
        locks = self._restart_lock_repo
        record = locks.acquire(*key, user_id)
        if record is None:
            stale = locks.get_if_stale(*key, _LOCK_TTL, use_modified=True)
            if stale and locks.release_if_stale(*key, stale.lock_token, _LOCK_TTL, use_modified=True):
                record = locks.acquire(*key, user_id)
        if record is None:
            yield False
            return
        lease = (*key, record.lock_token)
        context = _ACTIVE_LEASE.set(lease)
        try:
            yield True
        finally:
            _ACTIVE_LEASE.reset(context)
            try:
                locks.release(*lease)
            except Exception:
                logger.warning("Caller lifecycle lock release failed")

    def _assert_caller_lifecycle_held(self) -> None:
        # Renew/check ownership at every write boundary. A stale worker must
        # never publish its old progress or exception over a newer operation.
        lease = _ACTIVE_LEASE.get()
        if lease is None or not self._restart_lock_repo.renew(*lease):
            raise ConnectionError("Caller lifecycle lease lost")

    async def get_caller_connection(
        self, user_id: str, bot_id: str, owner_id: str,
        force_upgrade: bool = False, iam_token: str | None = None,
    ) -> dict[str, Any]:
        with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
            if not acquired:
                return {"instance": self.get_existing_caller_instance(user_id, bot_id, owner_id),
                        "connection": None, "need_poll": True}
            return await self._get_caller_connection(
                user_id, bot_id, owner_id, force_upgrade, iam_token,
            )

    async def refresh_existing_caller_instance(
        self, user_id: str, bot_id: str, owner_id: str,
        iam_token: str | None = None,
    ) -> dict[str, Any] | None:
        with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
            if not acquired:
                instance = self.get_existing_caller_instance(user_id, bot_id, owner_id)
                return {**instance, "status": "init"} if instance else None
            return await self._refresh_existing_caller_instance(user_id, bot_id, owner_id, iam_token)

    async def recover_existing_caller_instance(
        self, *, user_id: str, bot_id: str, owner_id: str, poll: bool,
        iam_token: str | None = None,
    ) -> bool:
        with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
            if not acquired:
                return False
            instance = self.get_existing_caller_instance(user_id, bot_id, owner_id)
            ext = instance.get("ext") if instance else None
            bot_uuid = ext.get("bot_uuid") if isinstance(ext, dict) else None
            if not instance or not isinstance(bot_uuid, str) or not bot_uuid.strip():
                raise BotNotFoundError("Caller instance not found")
            if poll or instance.get("status") == "init":
                instance = await self._refresh_existing_caller_instance(user_id, bot_id, owner_id, iam_token)
                if not instance or instance.get("status") == "failed":
                    raise ConnectionError("Caller recovery failed")
                if instance.get("status") != "success":
                    return False
            else:
                if instance.get("status") == "success":
                    health = await self.get_caller_instance_status(
                        user_id=user_id, bot_id=bot_id, owner_id=owner_id,
                    )
                    if health["alive"]:
                        return True
                result = await self._get_caller_connection(
                    user_id, bot_id, owner_id, force_upgrade=True, iam_token=iam_token,
                )
                if result.get("need_poll"):
                    return False
            health = await self.get_caller_instance_status(
                user_id=user_id, bot_id=bot_id, owner_id=owner_id,
            )
            return health["alive"]
