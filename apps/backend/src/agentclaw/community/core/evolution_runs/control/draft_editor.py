"""Apply only evaluated replacements to the Service Bot editor, with guarded compensation."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from avernet_genome.gene_paths import split
from avernet_genome.patch_models import GenomePatch

from agentclaw.community.core.bot_genome.canonical import revision_id
from agentclaw.community.core.bot_genome.capture.capture import (
    agents_md_text,
    capture_spec,
)
from agentclaw.community.core.bot_genome.models import RevisionStatus
from agentclaw.community.core.bot_genome.patch.ops import apply_patch
from agentclaw.community.core.content_store.tree import decode_tree_bytes
from agentclaw.community.core.workspace.protected_entries import protected_entry_refusal

from ..experience_exporter import genome_text_files
from .bot_evaluation import check_edits
from .objects import digest, require, safe_path
from .publication import documents, overlay
from .protocols import Failure, Rejected


def unchanged(ok):
    require(ok, "target_changed", Failure.CONFLICT)


@dataclass(frozen=True)
class Replacement:
    kind: str
    path: str
    before: bytes
    after: bytes


class Content:
    def __init__(self, registry, bot):
        self.registry, self.bot = registry, bot

    def read(self, key):
        data = self.registry.read_content(self.bot, key)
        unchanged("sha256:" + digest(data) == key)
        return data


def plan_edits(registry, bot, snapshot, candidate, patch, validator):
    """Rebuild the approved revision. A Skill is one replacement, including binary siblings."""
    parent = registry.get_revision(bot, snapshot.revision_ref)
    child = registry.get_revision(bot, candidate)
    unchanged(
        parent.revision.id == snapshot.revision_ref == child.revision.parent
        and child.revision.id == candidate
        and child.revision.status == RevisionStatus.CANDIDATE
        and (snapshot.publication or snapshot.draft_base in (None, parent.revision.id))
        and parent.policy == child.policy
        and revision_id(parent.spec, parent.policy) == parent.revision.id
        and revision_id(child.spec, child.policy) == candidate
    )
    content = Content(registry, bot)
    check_edits(
        patch,
        {
            "id": parent.revision.id,
            "text_files": genome_text_files(parent.spec, content.read),
        },
        snapshot,
    )
    result = apply_patch(parent.spec, patch.ops, content)
    unchanged(
        result.spec == child.spec
        and set(result.changed_files) == {op.target for op in patch.ops}
    )
    return parent, child, result


async def prepare_edits(registry, bot, snapshot, candidate, patch, validator, review):
    parent, child, result = plan_edits(
        registry, bot, snapshot, candidate, patch, validator
    )
    editor, merged = parent, child
    content = Content(registry, bot)
    pin = snapshot.publication
    if pin and pin["editor_revision"] != parent.revision.id:
        editor = registry.get_revision(bot, pin["editor_revision"])
        unchanged(
            editor.policy == parent.policy
            and revision_id(editor.spec, editor.policy) == pin["editor_revision"]
        )
        original = documents(registry, bot, editor)
        baseline = documents(registry, bot, parent)
        changed = set(result.changed_files)
        unchanged(changed <= original.keys())
        # A manual edit predating submission is still private. Combining it
        # with a winning file would create an unevaluated result.
        require(
            all(
                original[k] in (baseline[k], result.changed_files[k].after)
                or k in pin.get("replaceable", ())
                for k in changed
            ),
            "draft_edit_conflict",
            Failure.CONFLICT,
        )
        # Keep unpublished edits even on permitted documents outside the winning patch.
        if any(original.get(k) != v for k, v in baseline.items() if k not in changed):
            merged = await overlay(
                registry,
                bot,
                editor,
                original,
                {k: result.changed_files[k].after for k in changed},
                bot.owner_id,
                "eval:" + review["evaluation_id"],
            )
    else:
        original = {}
    replacements = []
    skills = set()

    def package(spec, name):
        entry = next(s for s in spec.skills if s.name == name)
        unchanged(entry.origin == "local")
        files = decode_tree_bytes(content.read(entry.digest))
        unchanged(bool(files))
        value = validator.validate_directory(list(files))
        unchanged(value.name == name and dict(value.files) == dict(files))
        return value.canonical_zip

    for op in patch.ops:
        change = result.changed_files[op.target]
        unchanged(
            change.text
            and change.before is not None
            and change.after is not None
            and change.before != change.after
        )
        kind, parts = split(op.target)
        unchanged(
            parts
            and all(
                p not in ("", ".", "..") and not set("/\\\0").intersection(p)
                for p in parts
            )
        )
        path = safe_path("/".join(parts))
        if kind == "skills" and len(parts) >= 2:
            name = parts[0]
            if name not in skills:
                replacements.append(
                    Replacement(
                        kind,
                        name,
                        package(editor.spec, name),
                        package(merged.spec, name),
                    )
                )
                skills.add(name)
        else:
            unchanged(
                (kind == "persona" and len(parts) == 1 and path.endswith(".md"))
                or (
                    kind == "resources"
                    and path.startswith("data/")
                    and not protected_entry_refusal(path)
                )
            )
            replacements.append(
                Replacement(
                    kind, path, original.get(op.target, change.before), change.after
                )
            )
    managed = {}
    if pin:
        # A replacement is authoritative only after the full editor and draft
        # ref have been verified. Unchanged, unmanaged manual bytes stay private.
        genes = set(pin.get("replaceable", ()))
        for gene, change in result.changed_files.items():
            if original.get(gene, change.before) != change.after:
                genes.add(gene)
        final_files = documents(registry, bot, merged)
        managed = {digest(gene.encode()): digest(final_files[gene]) for gene in genes}
    return editor, child, merged.revision.id, replacements, managed


class DraftEditor:
    """Use the editor's own ports. Do not apply a whole workspace or select a published stage."""

    def __init__(
        self,
        *,
        identity,
        resources,
        skills,
        reader,
        validator,
        locks,
        edit_locks,
        release,
        bot_record,
    ):
        self.identity, self.resources, self.skills = identity, resources, skills
        self.reader, self.validator = reader, validator
        self.locks, self.edit_locks = locks, edit_locks
        self.release, self.bot_record = release, bot_record

    def guard(self, bot, pair):
        info = self.edit_locks.get_lock(
            bot.bot_id, actor_id=bot.owner_id, owner_id=bot.owner_id
        )
        require(info.can_edit, "owner_required", Failure.DENIED)
        # The caller's ownership is checked separately. is_owner describes the lock holder.
        if info.need_lock:
            require(
                info.is_owner
                and info.lock is not None
                and info.lock.holder_user_id == bot.owner_id,
                "edit_lock_required",
                Failure.CONFLICT,
            )
        current = self.release(bot)
        unchanged(
            (current.publish_id, current.version)
            == (pair["publish_id"], pair["version"])
        )

    async def snapshot(self, bot, policy):
        observed = await capture_spec(self.reader, bot, validator=self.validator)
        return revision_id(observed.spec, policy)

    async def read(self, bot, edit):
        if edit.kind == "persona":
            text = await self.identity.read_identity_file(
                bot.entity_type,
                bot.entity_id,
                bot.bot_id,
                edit.path,
                bot.owner_id,
                engine_type=bot.engine_type,
                stage="draft",
            )
            return (agents_md_text(text) if edit.path == "AGENTS.md" else text).encode()
        if edit.kind == "skills":
            data = await self.skills.export_installed_package(
                bot=self.bot_record(bot),
                bot_id=bot.bot_id,
                owner_id=bot.owner_id,
                name=edit.path,
            )
            return self.validator.validate_zip(data).canonical_zip
        return await self.resources.read_file(
            entity_type=bot.entity_type,
            entity_id=bot.entity_id,
            bot_id=bot.bot_id,
            engine_type=bot.engine_type,
            path=edit.path,
            checked=True,
        )

    async def write(self, bot, edit, data):
        if edit.kind == "persona":
            await self.identity.update_bot_file(
                bot.entity_type,
                bot.entity_id,
                bot.bot_id,
                edit.path,
                data.decode(),
                bot.owner_id,
                engine_type=bot.engine_type,
                stage="draft",
            )
        elif edit.kind == "skills":
            await self.skills.upload_local_skill(
                bot_id=bot.bot_id,
                owner_id=bot.owner_id,
                actor_id=bot.owner_id,
                package=data,
            )
        else:
            folder, _, name = edit.path.rpartition("/")
            await self.resources.upload_file(
                entity_type=bot.entity_type,
                entity_id=bot.entity_id,
                bot_id=bot.bot_id,
                engine_type=bot.engine_type,
                target_dir=folder,
                filename=name,
                data=data,
            )

    async def restore(self, bot, written, guard):
        """Leave intervening user edits alone even when a later write failed."""
        failed = []
        for edit in reversed(written):
            try:
                guard()
                content = await self.read(bot, edit)
                if content == edit.before:
                    continue
                unchanged(content == edit.after)
                await self.write(bot, edit, edit.before)
                unchanged(await self.read(bot, edit) == edit.before)
            except Exception:
                failed.append(edit.kind + "/" + edit.path)
        return failed

    async def apply(
        self,
        ctx,
        bot,
        snapshot,
        review,
        pair,
        revision,
        raw,
        *,
        resume,
        mark_applying,
        delivery=None,
    ):
        from .delivery import save_draft

        registry = ctx.bots.registry.get()
        pin = snapshot.publication
        if pin:
            unchanged(
                (pair["publish_id"], pair["version"])
                == (pin["publish_id"], pin["version"])
            )
        parent, child, target, edits, managed = await prepare_edits(
            registry,
            bot,
            snapshot,
            revision,
            GenomePatch.model_validate_json(raw),
            self.validator,
            review,
        )
        axes = dict(env=ctx.environment, bot_id=bot.bot_id, entity_id=bot.entity_id)
        lock = self.locks.acquire(**axes, holder_user_id=bot.owner_id)
        require(lock is not None, "apply_busy", Failure.CONFLICT)
        written = []

        def guard():
            held = self.locks.get(**axes)
            require(
                held is not None and held.lock_token == lock.lock_token,
                "draft_lock_expired",
                Failure.CONFLICT,
            )
            unchanged(
                ctx.resolve_bot(snapshot) == bot and bot.owner_id == ctx.actor.owner
            )
            self.guard(bot, pair)
            refs = {r.name: r.revision for r in registry.list_refs(bot)}
            unchanged(refs.get("active") == snapshot.active_base)
            return refs.get("draft")

        def check():
            unchanged(guard() == snapshot.draft_base)

        try:
            previous = guard()
            current = await self.snapshot(bot, parent.policy)
            if (
                resume
                and current == target
                and previous in (snapshot.draft_base, target)
            ):
                unchanged(guard() == previous)
            else:
                unchanged(
                    previous == snapshot.draft_base and current == parent.revision.id
                )
                for edit in edits:
                    if (
                        edit.before == edit.after
                        and pin
                        and pin["draft_id"] is not None
                    ):
                        continue
                    check()
                    unchanged(await self.read(bot, edit) == edit.before)
                    check()
                    if not written:
                        mark_applying()
                        check()
                    written.append(edit)
                    await self.write(bot, edit, edit.after)
                    unchanged(await self.read(bot, edit) == edit.after)
                unchanged(await self.snapshot(bot, parent.policy) == target)
                check()
            final = registry.get_revision(bot, revision).revision
            unchanged(final == child.revision)
            receipt = save_draft(
                registry, bot, final, snapshot, review, editor_revision=target
            )
            return receipt | {
                **({"managed_documents": managed} if pin else {}),
                "editor_verified": True,
                "assets": len(edits),
                "publish_id": pair["publish_id"],
                "version": pair["version"],
            }
        except (Exception, asyncio.CancelledError) as exc:
            if written:
                failed = await self.restore(bot, written, check)
                if failed:
                    raise Rejected(Failure.CONFLICT, "draft_recovery_required") from exc
                raise Rejected(Failure.CONFLICT, "draft_rolled_back") from exc
            raise
        finally:
            try:
                self.locks.release(**axes, lock_token=lock.lock_token)
            except Exception:
                # A stale lock expires. Never replace a verified outcome or hide failed compensation.
                import logging

                logging.getLogger(__name__).warning("RSI draft lock release failed")
