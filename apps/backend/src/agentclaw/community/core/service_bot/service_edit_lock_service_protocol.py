"""Service API for service Bots and ordinary Team Space personal Bot locks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class ServiceEditLockInfo:
    """Public lock projection with caller standing separate from lock ownership."""

    lock: Any
    holder_name: str | None
    has_collaborators: bool
    is_owner: bool
    need_lock: bool
    can_edit: bool = False


@runtime_checkable
class ServiceEditLockServiceProtocol(Protocol):
    """Authorize and manage collaborative Bot locks.

    Existing service Bots retain their behavior. Ordinary personal cloud Bots
    are additionally supported only in a live Team Space; coding engines and
    desktop assets remain outside this extension. Mutations require explicit
    editor standing; reading a lock never grants edit permission. The existing
    class name and endpoint paths remain for compatibility.
    """

    def get_lock(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> ServiceEditLockInfo: ...

    def acquire_lock(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> Any: ...

    def release_lock(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> bool: ...

    def steal_lock(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> Any: ...


__all__ = ["ServiceEditLockInfo", "ServiceEditLockServiceProtocol"]
