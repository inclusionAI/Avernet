"""Serialize lifecycle mutations for one independent Caller across workers."""
from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from typing import Any, TypeVar

from agentclaw.community.core.expert_chat.errors import BotNotFoundError, CallerLifecycleBusyError, ConnectionError
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()
_LOCK_TTL = 120
_LOCK_RENEW_INTERVAL = 30
_T = TypeVar("_T")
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

    async def _finish_caller_mutation(self, operation: Coroutine[Any, Any, _T]) -> _T:
        # BaaS submissions run in a worker thread. Keep renewing the lease
        # until the provider reply and ledger write finish, even if the HTTP
        # task cancels. asyncio.wait does not cancel the operation.
        task = asyncio.create_task(operation)
        cancelled = False
        while not task.done():
            try:
                done, _ = await asyncio.wait({task}, timeout=_LOCK_RENEW_INTERVAL)
            except asyncio.CancelledError:
                cancelled = True
                continue
            if not done:
                try:
                    self._assert_caller_lifecycle_held()
                except Exception:
                    logger.warning("Caller lifecycle lease renewal failed")
        if cancelled:
            if not task.cancelled():
                task.exception()
            raise asyncio.CancelledError
        return task.result()

    async def get_caller_connection(
        self, user_id: str, bot_id: str, owner_id: str,
        force_upgrade: bool = False, iam_token: str | None = None,
    ) -> dict[str, Any]:
        artifact = None
        if not force_upgrade:
            artifact = self._resolve_build_artifact(bot_id, owner_id)
            instance = self.get_existing_caller_instance(user_id, bot_id, owner_id)
            if self._can_reuse_caller(instance, artifact[0].version or 1):
                try:
                    return self._reuse_caller_connection(instance, bot_id, user_id)
                except Exception as error:
                    # Preserve the existing failure record only if this exact
                    # instance remains current and no mutation has started.
                    with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
                        if acquired and self.get_existing_caller_instance(user_id, bot_id, owner_id) == instance:
                            self._record_caller_failure(user_id, bot_id, owner_id, instance.get("ext"), error)
                    raise

        with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
            if not acquired:
                instance = self.get_existing_caller_instance(user_id, bot_id, owner_id)
                if force_upgrade and not self._publication_in_flight(instance):
                    raise CallerLifecycleBusyError("Caller lifecycle busy; retry the upgrade")
                return {"instance": instance, "connection": None, "need_poll": True}
            return await self._finish_caller_mutation(self._get_caller_connection(
                user_id, bot_id, owner_id, force_upgrade, iam_token, artifact=artifact,
            ))

    @staticmethod
    def _publication_in_flight(instance: dict[str, Any] | None) -> bool:
        return bool(instance and instance.get("status") == "init"
                    and (instance.get("ext") or {}).get("baas_publish_id"))

    async def refresh_existing_caller_instance(
        self, user_id: str, bot_id: str, owner_id: str,
        iam_token: str | None = None,
    ) -> dict[str, Any] | None:
        instance = self.get_existing_caller_instance(user_id, bot_id, owner_id)
        if not self._publication_in_flight(instance):
            return instance
        with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
            if not acquired:
                return self.get_existing_caller_instance(user_id, bot_id, owner_id)
            return await self._finish_caller_mutation(
                self._refresh_existing_caller_instance(user_id, bot_id, owner_id, iam_token),
            )

    async def recover_existing_caller_instance(
        self, *, user_id: str, bot_id: str, owner_id: str, poll: bool,
        iam_token: str | None = None,
    ) -> bool:
        with self._caller_lifecycle_lock(user_id, bot_id, owner_id) as acquired:
            if not acquired:
                if not poll:
                    raise CallerLifecycleBusyError("Caller lifecycle busy; retry the restart")
                return False
            instance = self.get_existing_caller_instance(user_id, bot_id, owner_id)
            ext = instance.get("ext") if instance else None
            bot_uuid = ext.get("bot_uuid") if isinstance(ext, dict) else None
            if not instance or not isinstance(bot_uuid, str) or not bot_uuid.strip():
                raise BotNotFoundError("Caller instance not found")
            if poll or self._publication_in_flight(instance):
                instance = await self._finish_caller_mutation(
                    self._refresh_existing_caller_instance(user_id, bot_id, owner_id, iam_token),
                )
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
                result = await self._finish_caller_mutation(self._get_caller_connection(
                    user_id, bot_id, owner_id, force_upgrade=True, iam_token=iam_token,
                ))
                if result.get("need_poll"):
                    return False
            health = await self.get_caller_instance_status(
                user_id=user_id, bot_id=bot_id, owner_id=owner_id,
            )
            return health["alive"]
