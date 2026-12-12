"""Export a bot's copyable configuration as a manifest document.

The read half of bot copy, without the write half. Copy reads a source's script,
render screens and capability snapshot, serializes a document, and then creates a
destination bot with it; export performs the same reads, the same serialization,
and stops — returning the document instead of spending it on a creation.

**Why this exists.** The manifest format was already stored and delivered long
before it could be authored: a caller wanting a document for a bot that already
works had to retype what the platform already holds, and the only serializer that
reads a bot's configuration was reachable only by creating a second bot.

**The document is a reference, not a snapshot.** It names the source bot through
``sources.from_bot`` and the workspace rides that reference — so a consumer
depends on the source bot existing, on the same engine, in the same environment,
with a device binding. That is copy's contract and export inherits it: a
self-contained document would need a git or object-store source this surface does
not have.

**Warnings are derived from the source, never from the document.** The document
omits MCP, engine configuration and CLI tools by construction, so it can never be
evidence that they were omitted — only the reads know the source had them.

**Only the checks happen here.** Every observation the warnings need is a call
into a service that may be asynchronous (an engine-config read reaches a device),
so :meth:`BotManifestExporter.check` performs the refusals and returns the source
record, and :meth:`BotManifestExporter.render` turns already-gathered observations
into the document plus its warnings. The caller owns the awaits between them.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agentclaw.community.core.bot_copy.manifest_document import (
    build_manifest_document,
    derive_direct_cli_codes,
    derive_skill_sets_from_snapshot,
)

__all__ = [
    "EXPORTABLE_ENGINES",
    "NON_EXPORTABLE_LIFECYCLE",
    "BotExportObservations",
    "BotManifestExport",
    "BotManifestExporter",
    "BotNotExportable",
]

#: The engines a bot's configuration can be exported for. Shared with the copy
#: surface on purpose: "can this be copied" and "can this be exported" answer the
#: same question about the source, and two lists would drift.
EXPORTABLE_ENGINES = frozenset({"openclaw"})

#: Lifecycle states that make a bot's configuration unexportable. A deploying or
#: failed bot has no settled configuration to describe, and an unknown state is
#: not one this surface will guess at.
NON_EXPORTABLE_LIFECYCLE = frozenset({"DEPLOYING", "FAILED", "UNKNOWN"})

#: Warning texts. Constants rather than inline strings because the surface
#: publishes them to callers and the tests assert on their meaning.
WARN_MCP = (
    "MCP servers are not exported; a bot created from this document will have "
    "none of them"
)
WARN_ENGINE_CONFIG = (
    "engine configuration was not exported: the platform has no materializer "
    "for it, so a document declaring it would be refused"
)
WARN_CLI_TOOLS = "uploaded CLI binaries (cli_tools) were not exported"
WARN_TASK_NAV = (
    "task navigation was not exported: it clones the source bot's workflow "
    "permissions at apply time and would bind every consumer to this bot"
)
WARN_WORKSPACE_SYNC = (
    "the workspace is a reference to source bot {bot_id}; bots created from "
    "this document depend on that bot existing, on the same engine and "
    "environment, with a device binding"
)
WARN_UNREADABLE_ENGINE_CONFIG = (
    "engine configuration could not be read, so it is unknown whether the source "
    "had any"
)


class BotNotExportable(Exception):
    """The bot's configuration cannot be exported.

    ``status_code`` is the HTTP status the surface answers with; the exporter
    owns it so every caller maps a refusal the same way.
    """

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class BotManifestExport:
    """One successful export: the document, and what it does not carry."""

    bot_id: str
    document: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class BotExportObservations:
    """What the caller gathered from the source before rendering.

    Every member is read off the source rather than derived from the document,
    which is what lets the warnings say "the source had MCP" instead of "the
    document has no MCP".
    """

    #: MCP server codes enabled directly on the bot. Non-empty → the source had
    #: MCP, which this document does not carry.
    mcp_codes: frozenset[str] = frozenset()
    #: Uploaded binary names from the independent cli_tools store.
    cli_tool_names: tuple[str, ...] = ()
    #: Whether the source carries engine configuration. The default is
    #: ``False`` — "nothing observed" is not "observed and unknown", and
    #: defaulting to ``None`` would make every ordinary export warn that it
    #: might have engine config. ``None`` is reserved for a read that genuinely
    #: failed, which the surface sets deliberately.
    engine_config_present: bool | None = False
    #: Whether the source has workflow-permission grants the copy flow would
    #: have cloned — true for a bot in a business space, which is what a
    #: ``task_nav`` entry is for.
    has_task_nav_grants: bool = False


class BotManifestExporter:
    """Emit the document describing a bot's configuration, or refuse to."""

    def check(
        self,
        *,
        source: dict[str, Any] | None,
        bot_id: str,
        owner_id: str,
        is_collaborator: Any,
    ) -> dict[str, Any]:
        """Apply every refusal, in the order a caller can act on them.

        ``404`` when no bot is visible, ``403`` when the caller is neither its
        owner nor a collaborator, ``409`` when the engine or lifecycle state
        makes its configuration undescribable. Writes nothing.

        ``is_collaborator(bot_pk, owner_id)`` is injected rather than read here so
        this stays a pure function of its arguments and testable without a
        repository.
        """
        if source is None:
            raise BotNotExportable(404, f"bot {bot_id!r} not found")
        if source.get("owner_id") != owner_id and not is_collaborator(
            int(source["id"]), owner_id
        ):
            raise BotNotExportable(403, f"no edit permission on bot {bot_id!r}")
        engine = source.get("active_engine") or source.get("engine_type")
        if engine not in EXPORTABLE_ENGINES:
            raise BotNotExportable(
                409,
                f"export supports {sorted(EXPORTABLE_ENGINES)} bots only; "
                f"source engine={engine}",
            )
        status = source.get("status")
        if status in NON_EXPORTABLE_LIFECYCLE:
            raise BotNotExportable(
                409, f"source bot status {status} cannot be exported"
            )
        return source

    def render(
        self,
        *,
        source: dict[str, Any],
        owner_id: str,
        script_body: str,
        render_screen_rows: tuple[dict[str, str], ...],
        skill_snapshot: Any,
        observations: BotExportObservations | None = None,
        excludes: tuple[str, ...] = (),
    ) -> BotManifestExport:
        """Build the document from the caller's reads, with its warnings."""
        observations = observations or BotExportObservations()
        source_owner_id = source.get("owner_id") or owner_id
        document = build_manifest_document(
            script_body=script_body,
            source_bot_id=source["bot_id"],
            source_owner_id=source_owner_id,
            excludes=excludes,
            render_screen_rows=render_screen_rows,
            skill_sets=derive_skill_sets_from_snapshot(skill_snapshot),
            direct_cli_codes=derive_direct_cli_codes(skill_snapshot),
            # An exported document is meant to be reusable by a bot that is not
            # a clone of the source, so it must not carry a live grant clone.
            task_nav=False,
        )
        return BotManifestExport(
            bot_id=source["bot_id"],
            document=document,
            warnings=self._warnings(source["bot_id"], observations),
        )

    @staticmethod
    def _warnings(bot_id: str, observed: BotExportObservations) -> tuple[str, ...]:
        """Everything this document does not carry, named.

        Ordered by the document's own category order, so a reader comparing a
        document against its warnings walks them once. The workspace-reference
        warning is always last because it is always present: it is the one thing
        that makes the document a reference rather than a snapshot.
        """
        warnings: list[str] = []
        if observed.mcp_codes:
            warnings.append(WARN_MCP)
        if observed.cli_tool_names:
            warnings.append(WARN_CLI_TOOLS)
        if observed.engine_config_present is True:
            warnings.append(WARN_ENGINE_CONFIG)
        elif observed.engine_config_present is None:
            warnings.append(WARN_UNREADABLE_ENGINE_CONFIG)
        # ``task_nav`` is always omitted, but saying so only matters when the
        # source had grants the copy flow would have cloned.
        if observed.has_task_nav_grants:
            warnings.append(WARN_TASK_NAV)
        warnings.append(WARN_WORKSPACE_SYNC.format(bot_id=bot_id))
        return tuple(warnings)