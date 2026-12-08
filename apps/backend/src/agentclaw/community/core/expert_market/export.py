"""Describe an expert as a self-contained configuration manifest document.

The read half of an expert, without the creation half. ``ExpertCreationService``
binds a catalog revision to a repository and hands it to the Bot-creation flow;
this describes the same expert for a caller that wants the document itself — a
swarm agent's ``config_manifest``, most of all.

**The document is self-contained, and that is forced rather than chosen.** A bot
export names its source bot through ``sources.from_bot`` and rides that
reference; an expert cannot. The declarable source protocols are ``git``,
``oss`` and ``bot`` (``schema/sources.py``), and none of them addresses an
expert, so a document that tried to reference one would have no legal spelling.
The expert's identity therefore travels as inline ``content:`` — which the
manifest format already accepts and the apply compiler files without a fetch.

**Why this is not ``compile()``.** Compilation refuses unless the deployment
configured a credential-free HTTPS Git URL, requires a complete 40-hex commit,
and rewrites ``sources`` to that repository. Calling it here would make a
read-only read depend on repository configuration, and would emit a document
pointing at a repository the consumer then has to fetch. The two also answer
different questions: "bind this expert to a repo so it can become a bot" versus
"describe this expert so it can be reused somewhere else".

**Warnings are derived from the source, never from the document.** The document
omits skills, MCP and workspace resources by construction, so it can never be
evidence that they were omitted — only the catalog row knows the expert had
them.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from agentclaw.community.core.bot_config_manifest.schema.limits import (
    MAX_DOCUMENT_BYTES,
)

__all__ = [
    "ExpertExportNotAdaptable",
    "ExpertManifestExport",
    "ExpertManifestExporter",
    "IDENTITY_FILE_NAME",
]

#: The identity file name used when a persona entry does not declare one, and the
#: file a swarm agent is built around: the resolver passes it as
#: ``AgentSpec.identity_file`` and the document's own ``identity[].type`` agrees.
#:
#: This is *not* a fold target for ordinary experts — each declared file keeps its
#: own entry. Only ``claude_code`` folds, because its legal set is a single file.
IDENTITY_FILE_NAME = "AGENTS.md"

#: The one identity file ``claude_code`` accepts. Declared here so the fold target
#: is named once rather than spelled as a literal in the fold.
CLAUDE_CODE_IDENTITY_FILE = "CLAUDE.md"

#: Warning texts. Constants rather than inline strings because the surface
#: publishes them to callers and the tests assert on their meaning.
WARN_SKILLS = (
    "skills are not exported: a bot created from this document will have none "
    "of the expert's declared skills"
)
WARN_MCP = (
    "MCP servers are not exported: a bot created from this document will have "
    "none of them"
)
WARN_RESOURCES = (
    "workspace resources are not exported: the expert's declared resource "
    "destinations are omitted"
)
WARN_SELF_CONTAINED = (
    "the document declares no source: every file it carries is inline, so it "
    "depends on no repository, object store or bot"
)


class ExpertExportNotAdaptable(ValueError):
    """The expert cannot be described as a self-contained document.

    Distinct from :class:`ExpertNotFoundError`, which says the expert does not
    exist in the caller's scope. This one says it exists but cannot be exported:
    it declares no identity (a persona would be empty), or its inlined identity
    exceeds the manifest document limit.
    """


@dataclass(frozen=True)
class ExpertManifestExport:
    """One successful export: the document, and what it does not carry."""

    expert_id: str
    document: str
    warnings: tuple[str, ...] = ()


class ExpertManifestExporter:
    """Emit the document describing an expert's persona, or refuse to."""

    def render(self, *, expert_id: str, value: dict[str, Any]) -> ExpertManifestExport:
        """Build the document from one catalog row.

        ``value`` is what :meth:`ExpertCatalogServiceProtocol.get` returns: the
        stored ``manifest_template`` plus the decoded ``identity`` entries.
        Writes nothing and reads no repository.
        """
        identities = value.get("identity") or []
        if not identities:
            raise ExpertExportNotAdaptable(
                f"expert {expert_id!r} declares no identity content, so its "
                "document would carry an empty persona"
            )
        document = deepcopy(value["manifest_template"])
        manifest = document.setdefault("manifest", {})
        manifest["identity"] = self._identity_entries(identities, self._engine(value))
        # Dropped rather than left empty: the template's sources point at the
        # expert repository, and keeping them would reintroduce exactly the
        # fetch a self-contained export exists to remove.
        document.pop("sources", None)
        self._check_size(expert_id, document)
        return ExpertManifestExport(
            expert_id=expert_id,
            document=self._dump(document),
            warnings=self._warnings(value),
        )

    def _engine(self, value: dict[str, Any]) -> str:
        """The engine this document will be applied to.

        An expert declares none of its own — the catalogue validates every
        template as ``openclaw``/``personal``, and a swarm agent defaults to
        ``openclaw`` — so that is what the document is built for. Kept in one
        place because it decides whether the persona folds.
        """
        return str(value.get("engine") or "openclaw")

    def _identity_entries(
        self, identities: list[dict[str, Any]], engine: str
    ) -> list[dict[str, str]]:
        """One entry per declared file — except ``claude_code``, which folds.

        The expert declares ``SOUL.md``, ``IDENTITY.md``, ``AGENTS.md`` and so
        on, and every one of those is a legal identity file for an ``openclaw``
        bot. Emitting them as separate entries preserves what the author wrote:
        each file stays the file of that name, and its text is its own text.

        Folding them into a single ``AGENTS.md`` — an earlier version did — is
        not a formatting nicety, it is a lossy transform: three documents become
        one, headings are synthesised, and a reader can no longer tell where one
        file ended. It is also unnecessary: folding is only *required* for
        ``claude_code``, whose legal set is a single file, and that is the one
        case that still folds — the same shape expert creation already uses.
        """
        if engine != "claude_code":
            return [
                {
                    "type": str(identity.get("type") or IDENTITY_FILE_NAME),
                    "content": str(identity.get("content") or ""),
                }
                for identity in identities
                if str(identity.get("content") or "").strip()
            ]

        sections: list[str] = []
        for identity in identities:
            title = str(identity.get("type") or IDENTITY_FILE_NAME)
            content = str(identity.get("content") or "")
            sections.append(f"# {title}\n\n{content}")
        return [{"type": CLAUDE_CODE_IDENTITY_FILE, "content": "\n\n".join(sections)}]

    def _check_size(self, expert_id: str, document: dict[str, Any]) -> None:
        """Refuse here rather than let preflight answer with an opaque 413.

        The caller asked for a document; telling it *why* it cannot have one is
        this surface's job, not the manifest layer's.
        """
        size = len(self._dump(document).encode("utf-8"))
        if size > MAX_DOCUMENT_BYTES:
            raise ExpertExportNotAdaptable(
                f"expert {expert_id!r} exports {size} bytes, over the "
                f"{MAX_DOCUMENT_BYTES}-byte manifest limit"
            )

    def _dump(self, document: dict[str, Any]) -> str:
        """Serialize as YAML, the format the surface publishes.

        JSON is also valid YAML, and an earlier version emitted it because the
        expert compiler does — but this is an *export*, and the bot export (the
        contract this mirrors) emits real YAML via ``yaml.safe_dump``. A caller
        reading a document labelled 能力配置 YAML should not have to notice that
        it is one long line of braces.

        **Persona bodies are written as literal blocks (``|``).** Left to its
        default, PyYAML folds a multi-line string into a single-quoted scalar
        whose every source newline is representable only as a blank line *plus*
        a continuation line — so ``\\n\\n`` in the persona rendered as two empty
        lines, and every line carried the block's alignment indent. A literal
        block preserves the text verbatim: one blank line where the source has
        one, and the original relative indentation intact.

        ``sort_keys=False`` keeps the template's author order, and
        ``allow_unicode`` keeps an expert's Chinese persona readable instead of
        escaping every character.
        """
        import yaml

        class _Literal(str):
            """Marker type: render as a ``|`` block instead of a quoted scalar."""

        def _represent_literal(
            dumper: yaml.SafeDumper, data: _Literal
        ) -> yaml.ScalarNode:
            return dumper.represent_scalar(
                "tag:yaml.org,2002:str", str(data), style="|"
            )

        dumper = yaml.SafeDumper
        dumper.add_representer(_Literal, _represent_literal)

        # Wrap every identity body, and nothing else: the rest of the document
        # is structure, where a block scalar would only add noise.
        wrapped = deepcopy(document)
        for entry in (wrapped.get("manifest") or {}).get("identity") or []:
            if isinstance(entry, dict) and isinstance(entry.get("content"), str):
                entry["content"] = _Literal(entry["content"])

        rendered = yaml.dump(
            wrapped,
            Dumper=dumper,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        return rendered

    def _warnings(self, value: dict[str, Any]) -> tuple[str, ...]:
        """What the document does not carry, read off the source."""
        manifest = value.get("manifest_template", {}).get("manifest", {})
        warnings: list[str] = []
        if manifest.get("skills"):
            warnings.append(WARN_SKILLS)
        if manifest.get("mcp"):
            warnings.append(WARN_MCP)
        if "resources" in manifest:
            warnings.append(WARN_RESOURCES)
        warnings.append(WARN_SELF_CONTAINED)
        return tuple(warnings)