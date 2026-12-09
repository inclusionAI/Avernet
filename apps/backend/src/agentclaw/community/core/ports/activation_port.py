"""The activation write path, named by what the caller needs of it.

An outbound port (see this package's README): the ``mcp`` and ``skills``
materialisers record desired state through ordinary reads/writes plus narrow
Manifest Direct-claim commands, and this names exactly those — so the objects a delivery strategy
hands ``build_materialisers`` are typed by what is called rather than ``Any``.

**What it deliberately omits is ``project``.** ``DirectActivationServiceProtocol``
carries that parameter — record the desired state, and choose whether the
runtime projection runs with it. Choosing is the delivery strategy's job, not
the materialisers': ARCA projects as it writes, and the platform-managed teclaw
path closes the apply with one whole-artifact redeliver instead, so a
per-mutation projection there would be one redundant container round-trip per
skill and per MCP server. The materialisers must not be able to make that
choice, so the port they hold cannot offer it.

**Both implementers are wrappers, and they differ in exactly that value.**
``DeviceActivation`` delegates with ``project=True``, ``PlatformActivation``
with ``project=False``; both hold the same ``DirectActivationServiceProtocol``.
The service is never bound here raw — if it were, one family's behaviour would
rest on the parameter's *default* while the other stated its choice, and the
pair would only look symmetric.

Members are ``@abstractmethod`` on purpose. The backend runs no static type
checker, so a structurally-satisfied Protocol is verified by nothing at all;
abstract members make a dropped or renamed method fail at construction instead
of resolving to an inherited ``...`` stub that silently returns ``None``.
"""
from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from agentclaw.community.core.ports.mcp_config import McpConfigWriteIntent


@dataclass(frozen=True)
class DirectSkillRemoval:
    changed: bool = False
    mcp_codes: frozenset[str] = frozenset()
    refused: bool = False


@runtime_checkable
class DeferredSkillRemovalPort(Protocol):
    @abstractmethod
    async def remove_apply_skills_batch(
        self, *, skill_ids: frozenset[int], bot_id: str, owner_id: str,
        actor_id: str, apply_id: str | None,
    ) -> dict[int, DirectSkillRemoval]: ...


@runtime_checkable
class ActivationPort(Protocol):
    """What capability materialisation asks of activation.

    Apply claim/remove commands return the service receipt dictionary. Its
    ``changed`` boolean confirms an actual committed Bot mutation; successful
    no-ops return false. An unknown receipt does not prove a durable change.
    Apply claims also return ``outcome`` (created/updated/unchanged), computed
    by the repository transaction; alias-only cleanup can change persistence
    while leaving the effective capability unchanged.
    """

    @abstractmethod
    def list_installed_mcps(self, *, bot_id: str, owner_id: str, actor_id: str) -> set[str]: ...

    @abstractmethod
    def get_mcp_overrides(
        self, *, bot_id: str, owner_id: str, actor_id: str
    ) -> dict[str, dict]: ...

    @abstractmethod
    def set_supplied_capabilities(
        self, *, bot_id: str, owner_id: str, actor_id: str
    ) -> tuple[frozenset[str], frozenset[str]]:
        """(skill runtime names, MCP server codes) the bot's Sets supply; an apply leaves them alone."""
        ...

    @abstractmethod
    async def activate_mcp(
        self, *, server_code: str, bot_id: str, owner_id: str, actor_id: str
    ) -> Any: ...

    @abstractmethod
    async def set_mcp_override(
        self,
        *,
        server_code: str,
        config: dict | None,
        bot_id: str,
        owner_id: str,
        actor_id: str,
    ) -> Any: ...

    @abstractmethod
    async def deactivate_mcp(
        self, *, server_code: str, bot_id: str, owner_id: str, actor_id: str
    ) -> Any: ...

    @abstractmethod
    async def activate_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str
    ) -> Any: ...

    @abstractmethod
    async def deactivate_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str
    ) -> Any: ...

    @abstractmethod
    async def claim_apply_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str,
        apply_id: str | None,
    ) -> Any: ...

    @abstractmethod
    async def remove_apply_skill(
        self, *, skill_id: str, bot_id: str, owner_id: str, actor_id: str,
        apply_id: str | None,
    ) -> Any: ...

    @abstractmethod
    async def claim_apply_mcp(
        self, *, server_code: str, config: McpConfigWriteIntent[dict[str, Any]], bot_id: str,
        owner_id: str, actor_id: str, apply_id: str | None,
    ) -> Any: ...

    @abstractmethod
    async def remove_apply_mcp(
        self, *, server_code: str, bot_id: str, owner_id: str, actor_id: str,
        apply_id: str | None,
    ) -> Any: ...


__all__ = ["ActivationPort"]
