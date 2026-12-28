"""Freeze released documents and editor state independently, without moving any ref."""

import asyncio

from avernet_genome.errors import GenomeError
from avernet_genome.gene_paths import covers, overlaps
from avernet_genome.patch_models import GenomePatch
from avernet_genome.text_diff import unified_diff

from agentclaw.community.core.bot_genome.models import (
    Provenance,
    ProvenanceKind,
    RevisionStatus,
)

from ..experience_exporter import genome_text_files
from .bot_workspace import LEGACY_TARGET, published_document
from .objects import digest, require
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
    selected = {
        gene
        for gene in files
        if ctx.bots.include_document(gene, rules)
        and not any(overlaps(gene, pin) for pin in editor.policy.pins)
    }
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
    parent = editor
    if any(files[k] != data for k, data in released.items()):
        parent = asyncio.run(
            registry.capture(
                bot,
                created_by=Provenance(ProvenanceKind.USER, ctx.actor.owner),
                published_documents=released,
            )
        ).revision
        require(
            parent.policy == editor.policy
            and documents(registry, bot, parent) == files | released,
            "target_changed",
            Failure.CONFLICT,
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


def _delivery_source(ctx, rid):
    """Join the source receipt to the evaluation that authorized its delivery."""
    from .submissions import candidate_id

    def owned(key):
        row = ctx.journal.get(ctx.cfg.scopes["bot"], key)
        return row if row and row["id"] == key and ctx.owned(row) else None

    anchor = owned(rid)
    if not anchor:
        return None
    origin = anchor["payload"]["spec"]["api"].get("parent_run_id")
    source = owned(origin) if origin else anchor
    if not source or source["state"] != "completed":
        return None
    payload = source["payload"]
    job = payload.get("delivery") or {}
    eid = job.get("evaluation_id", source["id"])
    if not eid or (origin and eid != rid):
        return None
    evaluated = source
    if eid != source["id"]:
        evaluated = anchor if origin else owned(eid)
        if not evaluated or evaluated["state"] != "completed":
            return None
        data = evaluated["payload"]
        api = data["spec"]["api"]
        if (
            api.get("mode") != "evaluation"
            or api.get("parent_run_id") != source["id"]
            or payload["spec"]["api"].get("parent_run_id")
            or not api.get("candidate_id")
            or api["candidate_id"] != candidate_id(source)
            or data.get("candidate") != payload.get("candidate")
            or data["spec"].get("bot_experience")
            != payload["spec"].get("bot_experience")
            or data.get("parent_revision") != job.get("parent_revision")
        ):
            return None
    if not job.get("revision") or job["revision"] != evaluated["payload"].get(
        "candidate_revision"
    ):
        return None
    return payload


def replaceable(ctx, bot, pin, draft_ref):
    """Only a verified earlier delivery may authorize replacing divergent bytes."""
    if not pin["draft_id"] or not draft_ref:
        return []
    registry = ctx.bots.registry.get()
    meta = registry.get_revision(bot, draft_ref).revision
    rid = meta.created_by.run_id
    if not rid and meta.status == RevisionStatus.DRAFT and len(meta.evidence) == 1:
        kind, _, value = meta.evidence[0].partition(":")
        rid = value if kind == "eval" else None
    if not rid:
        return []
    p = _delivery_source(ctx, rid)
    if not p:
        return []
    old = p["spec"].get("bot_experience") or {}
    job = p.get("delivery") or {}
    if (
        old.get("bot_id") != bot.bot_id
        or old.get("entity_id") != bot.entity_id
        or old.get("owner_id") != bot.owner_id
        or job.get("status") != "draft"
        or not job.get("editor_verified")
        or job.get("draft_publication_id") != pin["draft_id"]
        or job.get("publish_id") != pin["publish_id"]
        or job.get("draft_revision", job.get("revision")) != draft_ref
        or not job.get("parent_revision")
    ):
        return []

    def read(rev):
        return documents(registry, bot, registry.get_revision(bot, rev))

    current = read(pin["editor_revision"])
    if "managed_documents" in job:
        # Carry provenance across changes of scope, but never restore ownership
        # of bytes edited by hand. Paths and contents stay out of the receipt.
        managed = job["managed_documents"]
        return sorted(
            gene
            for gene, data in current.items()
            if managed.get(digest(gene.encode())) == digest(data)
        )
    # Legacy receipts can attest only the files changed by that one winner.
    before, winner = read(job["parent_revision"]), read(job["revision"])
    return [
        gene
        for gene in winner
        if before.get(gene) != winner.get(gene)
        and current.get(gene) == winner.get(gene)
    ]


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
