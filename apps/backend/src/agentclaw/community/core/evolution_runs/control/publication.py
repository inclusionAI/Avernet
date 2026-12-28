"""Freeze released documents and editor state independently, without moving any ref."""

import asyncio

from avernet_genome.errors import GenomeError
from avernet_genome.gene_paths import covers
from avernet_genome.patch_models import GenomePatch
from avernet_genome.text_diff import unified_diff

from agentclaw.community.core.bot_genome.models import (
    Provenance,
    ProvenanceKind,
    RevisionStatus,
)

from ..experience_exporter import genome_text_files
from .bot_workspace import LEGACY_TARGET, published_document
from .objects import require
from .protocols import Failure, Rejected


def documents(registry, bot, revision):
    return genome_text_files(revision.spec, lambda key: registry.read_content(bot, key))


async def overlay(registry, bot, source, original, desired, actor, evidence):
    """Record a content-addressed view. No write to the editor or its draft ref."""
    ops = []
    for gene, data in sorted(desired.items()):
        if original[gene] != data:
            ops.append(
                dict(
                    op="file.edit",
                    target=gene,
                    edits=[
                        dict(
                            kind="diff",
                            diff=unified_diff(original[gene].decode(), data.decode()),
                        )
                    ],
                )
            )
    if not ops:
        return source
    patch = GenomePatch.model_validate(
        dict(
            patch_schema=1,
            base=source.revision.id,
            ops=ops,
            rationale="Bind scoped documents to the verified publication and editor snapshot",
            evidence=[evidence],
        )
    )
    saved = await registry.commit_patch(
        bot,
        patch,
        created_by=Provenance(ProvenanceKind.USER, actor),
        status=RevisionStatus.DRAFT,
    )
    return saved.revision


def freeze(ctx, bot, exp):
    """Deployments supply an authenticated publication resolver, never a caller path."""
    if not callable(getattr(type(ctx.bots), "published_workspace", None)):
        return {"revision_ref": ctx.parent(bot)}
    try:
        return _freeze(ctx, bot, exp)
    except (GenomeError, OSError, ValueError) as exc:
        raise Rejected(Failure.CONFLICT, "publication_unavailable") from exc


def _freeze(ctx, bot, exp):
    resolve = ctx.bots.published_workspace
    registry = ctx.bots.registry.get()
    source = resolve(bot)
    publish_id, version, draft_id, root = source
    editor = asyncio.run(
        registry.capture(
            bot, created_by=Provenance(ProvenanceKind.USER, ctx.actor.owner)
        )
    ).revision
    files = documents(registry, bot, editor)
    rules = tuple(exp.get("allowed_genes") or (LEGACY_TARGET,))
    selected = {gene for gene in files if ctx.bots.include_document(gene, rules)}
    released = {}
    for gene in selected:
        data = published_document(root, gene, optional=True)
        if data is not None:
            released[gene] = data
    require(
        all(any(covers(rule, gene) for gene in released) for rule in rules),
        "no_published_documents",
        Failure.CONFLICT,
    )
    parent = asyncio.run(
        overlay(
            registry,
            bot,
            editor,
            files,
            released,
            ctx.actor.owner,
            f"eval:publication-{publish_id}",
        )
    )
    require(resolve(bot) == source, "target_changed", Failure.CONFLICT)
    return {
        "revision_ref": parent.revision.id,
        "publication": {
            "publish_id": publish_id,
            "version": version,
            "draft_id": draft_id,
            "editor_revision": editor.revision.id,
            "documents": sorted(released),
        },
    }


def repeated_candidate(registry, bot, patch, pin):
    """Re-evaluate only an exact match to the pinned draft's prior candidate.

    The registry has already validated this run's policy and patch. Do not
    forge a second candidate ref, adopt an owner draft or inherit any score.
    """
    from agentclaw.community.core.bot_genome.canonical import revision_id
    from agentclaw.community.core.bot_genome.patch.ops import apply_patch
    from .bot_workspace import EvalParentMismatch

    class Reader:
        def read(self, key):
            return registry.read_content(bot, key)

    parent = registry.get_revision(bot, patch.base)
    expected = pin["editor_revision"]
    draft = registry.get_revision(bot, expected)
    meta = draft.revision
    if (
        meta.id != expected
        or meta.status != RevisionStatus.CANDIDATE
        or meta.parent != patch.base
        or meta.created_by.kind != ProvenanceKind.STRATEGY_RUN
        or not meta.created_by.run_id
        or not any(
            r.name.startswith(f"candidate/{meta.created_by.run_id}/")
            and r.revision == expected
            for r in registry.list_refs(bot)
        )
        or revision_id(
            apply_patch(parent.spec, patch.ops, Reader()).spec, parent.policy
        )
        != expected
    ):
        raise EvalParentMismatch("proposal is not the previous draft candidate")
    return expected
