"""Who and what one apply runs as.

Built once at the top of an apply and handed to every materialiser, so that a
materialiser never re-derives an identity. It carries identity, addressing and
resolved capabilities, and nothing else.

A materialiser reaches its area through the owning service
(``BotStartupScriptService``, ``DirectActivationService``), which is where the
write and its guards already live, so there is no addressing helper here. One
that genuinely needs a coordinate imports ``CONFIG_SURFACE`` directly, and
lazily: that table indexes six core packages, one of which reaches the DI
container at import time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from agentclaw.community.core.apply_engine.capabilities import (
    Capabilities,
)
from agentclaw.community.core.skill_center.capability_projection_reconcile import (
    CapabilityWriteScope,
)


@dataclass
class CapabilityApplyState:
    """Cross-category facts handed down within one apply wave."""

    final_skill_dependency_codes: frozenset[str] | None = None
    manifest_mcp_candidates: dict[str, frozenset[str]] = field(default_factory=dict)
    delivered_mcp_codes: set[str] = field(default_factory=set)
    failed_bot_file_syncs: set[tuple[str, str]] = field(default_factory=set)


@dataclass(frozen=True)
class ApplyContext:
    """The identity and addressing one apply runs under.

    Built once at the top of an apply and handed to every materialiser's
    ``resolve``, ``plan`` and ``write``. One filled-in example::

        ApplyContext(
            bot_id="bot_42",
            owner_id="usr_owner",
            actor_id="usr_collaborator",
            entity_id="ent_7",
            env="prod",
            tenant="acme",
            engine_type="claude_code",
            bot_type="arca",
            bot={...},                       # the bot record; see below
            capabilities=Capabilities(...),
            apply_id="ap_01HZX8",            # None on a dry run
        )

    ``bot`` is normally the full bot record read from the database. On exactly
    one path it is a **minimal stand-in**: the creation job's pre-container
    phase runs before the bot row exists, so
    ``config_manifest_apply_service`` substitutes a four-key dict::

        {
            "bot_id": "bot_42",
            "entity_id": "ent_7",
            "active_engine": "claude_code",
            "bot_type": "arca",
        }

    The materialiser that runs in that phase
    (``script``) reads only ``engine_type``, ``env`` and ``tenant``, so the
    stand-in is sufficient there.

    Created by: ``services/config_manifest_apply_service._context``.
    Consumed by: every materialiser stage, ``apply/orchestrator``, and the
    fetch pipeline through the narrower ``source_resolver.FetchContext`` protocol.

    ``owner_id`` and ``actor_id`` differ on a shared bot: the bot is resolved as
    the *owner's*, while the actor is whoever is applying. Materialisers that
    call a bot-configuration service pass both, exactly as the routers do.
    """

    artifact_categories: frozenset[str] | None = field(default=None, kw_only=True)
    #: Participating artifact categories for the closing delivery; None outside apply.

    bot_id: str
    #: Stable owner coordinate for identity files and workspace resources.
    owner_id: str
    #: Who is applying. On a shared bot this is a collaborator, not the owner —
    #: the distinction an audit field must not lose.
    actor_id: str
    #: Storage key, resolved server-side from the bot record. Never a request
    #: parameter and never a response field.
    entity_id: str
    #: The deployment environment, e.g. ``"prod"``. One of the three axes
    #: ``${BOT_*}`` placeholders substitute against, and one axis of the
    #: content store's scope.
    env: str
    #: The tenant, e.g. ``"acme"``, read from the ambient request context.
    #: The second placeholder axis.
    tenant: str
    #: The bot's active engine, e.g. ``"claude_code"``. The third placeholder
    #: axis, and what capabilities resolve against.
    engine_type: str
    #: The bot's family, e.g. ``"arca"`` or ``"teclaw"``. Decides which
    #: delivery strategy runs and how the phases are ordered.
    bot_type: str
    #: The bot record, carried rather than re-fetched so a materialiser needing
    #: engine or template facts has them. On the creation job's pre-container
    #: phase this is the four-key stand-in described in the class docstring,
    #: because the row does not exist yet.
    bot: dict[str, Any]
    #: Which constructs this bot can actually take, resolved from
    #: ``engine_type`` and ``bot_type``. A materialiser asks it two things:
    #: ``capabilities.supports(Section.SCRIPT)`` and, when that is
    #: false, ``capabilities.reason_for(...)`` for the refusal string it puts
    #: on the entry's report row.
    #:
    #: Resolved once per apply and carried, so a single resolution cannot
    #: disagree with itself midway through. Re-asked at apply time rather than
    #: trusted from the ``PUT`` that accepted the document: a bot's engine can
    #: change after a manifest is stored, and the construct that was appliable
    #: then may not be now.
    capabilities: Capabilities
    #: This apply's own id, e.g. ``"ap_01HZX8"``, stamped into every receipt the
    #: fetch pipeline files so "what did apply X fetch" is an indexed read.
    #: ``None`` only for a dry run, which mints no id by the same rule that
    #: makes it write no report row. The entry-identity half of that linkage is
    #: per fetch and rides the materialiser's call instead.
    apply_id: Optional[str] = None
    capability_state: CapabilityApplyState = field(default_factory=CapabilityApplyState)
    capability_write_scope: CapabilityWriteScope | None = None
    #: Verified subject whose personal MCP permission may be queried, if any.
    permission_subject: str | None = None

    #: Bot owner at execution time, independent of the storage coordinate.
    current_owner_id: str | None = field(default=None, kw_only=True)

    @property
    def mcp_owner_id(self) -> str:
        """Principal for MCP permissions and personal configuration."""
        return self.current_owner_id or str(self.bot.get("owner_id") or self.owner_id)

    @property
    def defer_capability_projection(self) -> bool:
        return self.capability_write_scope is not None


__all__ = ["ApplyContext", "CapabilityApplyState"]
