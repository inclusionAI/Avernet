"""User-authenticated, Bot-scoped legacy BCN binding management.

The caller must already have passed the Bot read/write gate. Owner is a trusted
resolved address, never the collaborating caller. Bindings retain their source
IDs; this surface does not migrate or recreate existing routing targets.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class BcnBinding:
    id: str
    target_id: str
    account_ref: str
    env: str
    status: str
    config: dict[str, Any]
    created_at: str | int | None = None
    managed_channel_id: int | None = None


@dataclass(frozen=True)
class BcnBindings:
    items: list[BcnBinding]
    target_id: str
    callback_url: str


@runtime_checkable
class BcnChannelServiceProtocol(Protocol):
    def list_bindings(
        self, bot_id: str, owner_id: str, headers: Mapping[str, str]
    ) -> BcnBindings: ...

    def create_binding(
        self,
        bot_id: str,
        owner_id: str,
        config: dict[str, Any],
        headers: Mapping[str, str],
    ) -> BcnBinding: ...

    def delete_binding(
        self, bot_id: str, owner_id: str, binding_id: str, headers: Mapping[str, str]
    ) -> None: ...
