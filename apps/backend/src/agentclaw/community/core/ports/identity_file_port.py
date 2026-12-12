"""A bot's identity files, named by what the caller needs of them.

An outbound port (see this package's README): the ``identity`` materialiser
lists, reads and writes a bot's identity files, and this names exactly those
three operations.

**It is a narrowing, and a large one.** ``IdentityService`` has fifteen public
methods — entity files as well as bot files, path resolution, validation,
``sync_agents_md``. The materialiser needs three. Handed the service a
materialiser could reach any of the other twelve; handed the port, it cannot.

**Two implementations, split on where the write lands** — the same axis the
delivery families split on everywhere else:

* ``DeviceIdentity`` (ARCA) forwards to ``IdentityService``, which writes the
  file into the bot's live container.
* ``PlatformIdentity`` (platform-managed teclaw) writes one object per identity
  file into the managed-files store and never touches a container; the composed
  artifact is the delivery.

**Signatures are positional, unlike this package's other ports.** They mirror
``IdentityService``'s own contract — ``(entity_type, entity_id, bot_id, …)``
then the operation's arguments, then owner or operator — because the device
implementation forwards to that service verbatim.

Members are ``@abstractmethod`` on purpose, and every implementation —
``IdentityService`` included — **inherits** this port rather than merely
satisfying it structurally. The backend runs no static type checker, so a
structurally-satisfied Protocol is verified by nothing at all; abstract members
make a dropped or renamed method fail at construction instead of resolving to
an inherited ``...`` stub that silently returns ``None``. The DI provider used
to carry a hand-rolled ``isinstance`` check for exactly that drift; the base
class is the check now.
"""
from __future__ import annotations

from abc import abstractmethod
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class IdentityFilePort(Protocol):
    """The three identity-file operations the ``identity`` materialiser needs."""

    @abstractmethod
    async def list_bot_files(
        self,
        entity_type: str,
        entity_id: str,
        bot_id: str,
        owner_id: str,
        *,
        engine_type: str | None = None,
        stage: str = "draft",
    ) -> list[tuple[str, bool]]:
        """Known file states. A listed False is known empty/absent and equals
        empty text; an omitted name also reads as empty text. Device ports
        enumerate the whitelist (bool(content)); a platform port enumerates
        its stored objects. Empty writes clear the corresponding domain value.
        """
        ...

    @abstractmethod
    async def read_identity_file(
        self,
        entity_type: str,
        entity_id: str,
        bot_id: str,
        file_type: str,
        owner_id: str,
        *,
        engine_type: str | None = None,
        stage: str = "draft",
    ) -> str: ...

    @abstractmethod
    async def update_bot_file(
        self,
        entity_type: str,
        entity_id: str,
        bot_id: str,
        file_type: str,
        content: str,
        operator_id: str,
        engine_type: str | None = None,
        *,
        stage: str = "draft",
    ) -> Any: ...


@runtime_checkable
class IdentityFileSnapshotPort(IdentityFilePort, Protocol):
    """Identity stores that already read the bodies while listing file presence."""

    @abstractmethod
    async def read_bot_file_contents(
        self,
        entity_type: str,
        entity_id: str,
        bot_id: str,
        owner_id: str,
        *,
        engine_type: str | None = None,
        stage: str = "draft",
    ) -> dict[str, str]: ...


__all__ = ["IdentityFilePort", "IdentityFileSnapshotPort"]
