"""Freeze released documents and editor state independently, without moving any ref."""

import asyncio

from avernet_evolution.core.evolution_strategy.path_glob import matches
from avernet_genome.errors import GenomeError
from avernet_genome.gene_paths import covers, overlaps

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


def freeze(ctx, bot, exp):
    """Deployments supply an authenticated publication resolver, never a caller path."""
    if not callable(getattr(type(ctx.bots), "published_workspace", None)):
        require(
            not any(r.startswith("glob:") for r in exp.get("allowed_genes", ())),
            "published_scope_required",
        )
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
    # A strategy sees only its authorized subset. Establish the clean base
    # independently over every editable document, including those out of scope.
    released, full = {}, {}
    for gene in files:
        if not ctx.bots.include_document(gene, (gene,)) or any(
            overlaps(gene, pin) for pin in editor.policy.pins
        ):
            continue
        data = published_document(root, gene, optional=True)
        if data is None:
            # A local-only asset stays in the captured revision, never in the
            # strategy input. Adding or editing one still changes that revision.
            continue
        full[gene] = data
    if any(rule.startswith("glob:") for rule in rules):
        # Resolve only after publication, pin and engine eligibility checks.
        # No wildcard is ever passed to Genome or the draft editor.
        selected = set()
        for rule in rules:
            if rule.startswith("glob:"):
                found = {key for key in full if matches(rule[5:], key)}
                require(found, "no_published_documents", Failure.CONFLICT)
                selected.update(found)
            else:
                selected.add(rule)
        require(len(selected) <= 64, "too_many_matching_genes")
        rules = tuple(sorted(selected))
        exp["allowed_genes"] = list(rules)
    for gene, data in full.items():
        if ctx.bots.include_document(gene, rules):
            released[gene] = data
    require(
        all(any(covers(rule, gene) for gene in released) for rule in rules),
        "no_published_documents",
        Failure.CONFLICT,
    )

    def capture(values):
        if all(files[k] == data for k, data in values.items()):
            return editor
        result = asyncio.run(
            registry.capture(
                bot,
                created_by=Provenance(ProvenanceKind.USER, ctx.actor.owner),
                published_documents=values,
            )
        ).revision
        require(
            result.policy == editor.policy
            and documents(registry, bot, result) == files | values,
            "target_changed",
            Failure.CONFLICT,
        )
        return result

    parent = capture(released)
    published_base = (parent if full == released else capture(full)).revision.id
    require(resolve(bot) == source, "target_changed", Failure.CONFLICT)
    return {
        "revision_ref": parent.revision.id,
        "publication": {
            "publish_id": publish_id,
            "version": version,
            "draft_id": draft_id,
            "editor_revision": editor.revision.id,
            "published_base": published_base,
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


def guard_draft(ctx, bot, exp):
    """Only the exact, verified previous draft may differ from the publication."""
    pin = exp["publication"]
    editor = pin["editor_revision"]
    ref = exp["draft_base"]
    published = pin["published_base"]
    previous = None
    if pin["draft_id"] and ref:
        meta = ctx.bots.registry.get().get_revision(bot, ref).revision
        # Legacy merged drafts may contain preexisting manual work.
        if meta.status == RevisionStatus.CANDIDATE and meta.created_by.run_id:
            previous = _delivery_source(ctx, meta.created_by.run_id)
    job = (previous or {}).get("delivery") or {}
    old = (previous or {}).get("spec", {}).get("bot_experience") or {}
    verified = (
        job.get("status") == "draft"
        and job.get("editor_verified")
        and old.get("bot_id") == bot.bot_id
        and old.get("entity_id") == bot.entity_id
        and old.get("owner_id") == bot.owner_id
        and job.get("draft_publication_id") == pin["draft_id"]
        and job.get("publish_id") == pin["publish_id"]
        and job.get("revision") == ref
        and job.get("draft_revision", ref) == ref
    )
    origin = (old.get("publication") or {}).get("published_base")
    if published == editor == exp["revision_ref"]:
        # A clean restore supersedes stale refs from an older publication or
        # draft. For the same delivery, catch deleted files absent from capture.
        require(
            not verified or not origin or origin == published,
            "draft_edit_conflict",
            Failure.CONFLICT,
        )
        return
    require(
        verified
        and published
        and editor == ref
        and (origin or job.get("parent_revision")) == published,
        "draft_edit_conflict",
        Failure.CONFLICT,
    )
    pin["intact_draft"] = ref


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
