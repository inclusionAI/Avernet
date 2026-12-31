"""Published inputs and repeat delivery with the previous editor content intact."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from agentclaw.community.core.bot_genome.canonical import revision_id
from agentclaw.community.core.bot_genome.capture import capture_spec
from agentclaw.community.core.bot_genome.registry import DEFAULT_POLICY
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.control.review import review_evidence
from .test_draft_editor import case as case, run, submit


def existing(c):
    c.data["SOUL.md"] = b"unpublished\n"
    captured = asyncio.run(capture_spec(c.reader, c.bot, validator=c.validator))
    c.blobs.update(captured.writes)
    current = revision_id(captured.spec, DEFAULT_POLICY)
    c.revisions[current] = NS(
        spec=captured.spec, policy=DEFAULT_POLICY, revision=NS(id=current)
    )
    c.refs["draft"] = current
    c.spec["bot_experience"].update(
        draft_base=current,
        publication=dict(
            publish_id=12,
            version=7,
            editor_revision=current,
            draft_id=13,
            intact_draft=current,
            documents=list(c.files),
        ),
    )
    c.p["review"]["evidence_sha256"] = review_evidence(c.ctx, c.row, c.row)
    return current


@pytest.mark.parametrize("mode", ["success", "failure", "edit", "release"])
def test_previous_draft(case, mode):
    c = case
    current = existing(c)
    payload = submit(c)
    if mode == "edit":
        c.data["SOUL.md"] = b"manual"
    if mode == "failure":
        c.resources.upload_file.side_effect = RuntimeError("offline")
    if mode == "release":
        c.release.version += 1
    receipt = run(c, payload)
    if mode == "success":
        assert receipt["status"] == "draft" and receipt["editor_verified"]
        assert c.data["SOUL.md"] == b"new\n" and c.refs["draft"] == c.candidate
    else:
        assert receipt["status"] == ("rolled_back" if mode == "failure" else "failed")
        assert c.data["SOUL.md"] == (b"manual" if mode == "edit" else b"unpublished\n")
        assert c.refs["draft"] == current
        if mode == "edit":
            assert receipt["error_code"] == "draft_edit_conflict"
            c.identity.update_bot_file.assert_not_awaited()
    assert c.refs["active"] == c.base


@pytest.mark.parametrize(
    "draft_text", [b"private draft\n", b"long" * 20000 + b"\n"], ids=["short", "large"]
)
def test_published_input_sqlite_without_moving_draft(case, tmp_path, draft_text):
    from agentclaw.community.core.bot_genome.models import (
        Provenance,
        ProvenanceKind,
        RefMover,
        RefUpdate,
    )
    from agentclaw.community.core.evolution_runs.control.publication import (
        freeze,
        documents,
    )
    from tests.community.core.bot_genome.service_fixtures import World

    c = case
    world = World(tmp_path)
    world.reader = c.reader
    registry = world.registry
    actor = Provenance(ProvenanceKind.USER, c.bot.owner_id)
    old = asyncio.run(registry.capture(c.bot, created_by=actor)).revision
    c.data["SOUL.md"] = draft_text
    draft = asyncio.run(registry.capture(c.bot, created_by=actor)).revision
    registry.move_ref(
        c.bot,
        RefUpdate("draft", draft.revision.id, None, reason="edit"),
        actor=actor,
        mover=RefMover.OWNER,
    )
    release = tmp_path / "release"
    (release / "workspace").mkdir(parents=True)
    (release / "workspace/SOUL.md").write_bytes(b"old\n")

    class Ports:
        def published_workspace(self, bot):
            return 12, 7, 13, release

        def include_document(self, gene, rules):
            return gene in rules

    ports = Ports()
    ports.registry = NS(get=lambda: registry)
    c.ctx.bots = ports
    captured = freeze(c.ctx, c.bot, dict(allowed_genes=["persona/SOUL.md"]))
    selected = {"allowed_genes": ["glob:persona/*.md"]}
    assert freeze(c.ctx, c.bot, selected) == captured
    assert selected["allowed_genes"] == ["persona/SOUL.md"]
    with pytest.raises(Rejected, match="no_published_documents"):
        freeze(c.ctx, c.bot, {"allowed_genes": ["glob:persona/NOT-*.md"]})
    assert captured["revision_ref"] == old.revision.id
    assert captured["publication"]["editor_revision"] == draft.revision.id
    assert (
        documents(registry, c.bot, registry.get_revision(c.bot, "draft"))[
            "persona/SOUL.md"
        ]
        == draft_text
    )
    assert c.data["SOUL.md"] == draft_text
    assert [r.name for r in registry.list_refs(c.bot)] == ["draft"]
    c.identity.update_bot_file.assert_not_awaited()


def test_unsafe_publication_does_not_fall_back_to_draft(tmp_path):
    from agentclaw.community.core.evolution_runs.control.bot_workspace import (
        EvalParentMismatch,
        published_document,
    )

    (tmp_path / "workspace").mkdir()
    unsafe = tmp_path / "workspace/SOUL.md"
    with pytest.raises(EvalParentMismatch):
        published_document(tmp_path, "persona/SOUL.md")
    unsafe.symlink_to(tmp_path / "missing")
    with pytest.raises(EvalParentMismatch):
        published_document(tmp_path, "persona/SOUL.md")


def test_repeat_candidate_is_re_evaluated_without_claiming_another_run(case, tmp_path):
    from agentclaw.community.core.bot_genome.models import (
        Provenance,
        ProvenanceKind,
        RunScope,
        RevisionStatus,
    )
    from agentclaw.community.core.bot_genome.errors import PatchRejected
    from agentclaw.community.core.evolution_runs.control.publication import (
        repeated_candidate,
    )
    from agentclaw.community.core.evolution_runs.control.bot_workspace import (
        EvalParentMismatch,
    )
    from tests.community.core.bot_genome.service_fixtures import World

    c = case
    world = World(tmp_path)
    world.reader = c.reader
    registry = world.registry
    asyncio.run(
        registry.capture(c.bot, created_by=Provenance(ProvenanceKind.USER, "owner"))
    )

    def record(rid):
        return asyncio.run(
            registry.commit_patch(
                c.bot,
                c.patch,
                created_by=Provenance(
                    ProvenanceKind.STRATEGY_RUN,
                    "test@1.0.0",
                    run_id=rid,
                    principal="owner",
                ),
                run=RunScope(rid, "test@1.0.0", tuple(c.files)),
                status=RevisionStatus.CANDIDATE,
            )
        )

    record("prior")
    with pytest.raises(PatchRejected) as err:
        record("current")
    assert err.value.reasons[0].code == "already_recorded"
    assert (
        repeated_candidate(registry, c.bot, c.patch, {"editor_revision": c.candidate})
        == c.candidate
    )
    with pytest.raises(EvalParentMismatch):
        repeated_candidate(registry, c.bot, c.patch, {"editor_revision": c.base})
    assert len(registry.list_refs(c.bot)) == 1


@pytest.mark.parametrize(
    "scope", [["persona/SOUL.md"], ["persona/SOUL.md", "resources/data"]]
)
def test_manual_draft_blocks_even_when_the_new_patch_would_edit_another_file(
    case, tmp_path, scope
):
    from agentclaw.community.core.bot_genome.models import (
        Provenance,
        ProvenanceKind,
        RefMover,
        RefUpdate,
    )
    from agentclaw.community.core.evolution_runs.control.publication import (
        freeze,
        guard_draft,
    )
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected
    from agentclaw.community.core.evolution_runs.control.bot_evaluation import (
        OpenClawBotEvaluation,
    )
    from tests.community.core.bot_genome.service_fixtures import World

    c = case
    world = World(tmp_path)
    world.reader = c.reader
    registry = world.registry
    actor = Provenance(ProvenanceKind.USER, c.bot.owner_id)
    release = tmp_path / "release"
    folder = release / "workspace"
    (folder / "data").mkdir(parents=True)
    (folder / "SOUL.md").write_bytes(c.data["SOUL.md"])
    (folder / "data/notes.md").write_bytes(c.data["notes.md"])
    from agentclaw.community.core.evolution_runs.control.bot_workspace import (
        asset_paths,
    )

    for gene, data in c.files.items():
        if gene.startswith("skills/"):
            target = release / asset_paths(gene)[0]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    c.data.update({"SOUL.md": b"old\n", "notes.md": b"unfinished work\n"})
    draft = asyncio.run(registry.capture(c.bot, created_by=actor)).revision
    registry.move_ref(
        c.bot,
        RefUpdate("draft", draft.revision.id, None, reason="user edit"),
        actor=actor,
        mover=RefMover.OWNER,
    )

    class Ports(OpenClawBotEvaluation):
        def resolve(self, spec):
            return c.bot

        def open_pair(self, *args):
            raise AssertionError

        def published_workspace(self, bot):
            return 12, 7, 13, release

    ports = Ports(
        registry=NS(get=lambda: registry),
        chats=None,
        feedback=None,
        evaluator_ref="test@1",
        ttl_minutes=10,
        max_duration_s=600,
    )
    c.ctx.bots = ports
    pin = freeze(c.ctx, c.bot, dict(allowed_genes=scope))
    assert pin["revision_ref"] == (c.base if len(scope) > 1 else draft.revision.id)
    assert pin["publication"]["published_base"] == c.base
    with pytest.raises(Rejected) as exc:
        guard_draft(c.ctx, c.bot, pin | {"draft_base": draft.revision.id})
    assert exc.value.code == "draft_edit_conflict"
    assert c.data["notes.md"] == b"unfinished work\n"
    assert registry.get_revision(c.bot, "draft").revision.id == draft.revision.id
    c.identity.update_bot_file.assert_not_awaited()
    c.data["notes.md"] = c.files["resources/data/notes.md"]
    restored = freeze(c.ctx, c.bot, dict(allowed_genes=scope))
    guard_draft(c.ctx, c.bot, restored | dict(draft_base=draft.revision.id))
    assert restored["publication"]["editor_revision"] == c.base


def test_unpublished_manual_edit_is_protected_even_before_submission(case):
    current = existing(case)
    case.spec["bot_experience"]["publication"].pop("intact_draft", None)
    case.p["review"]["evidence_sha256"] = review_evidence(case.ctx, case.row, case.row)
    receipt = run(case, submit(case))
    assert (
        receipt["status"] == "failed" and receipt["error_code"] == "draft_edit_conflict"
    )
    assert case.data["SOUL.md"] == b"unpublished\n" and case.refs["draft"] == current
    case.identity.update_bot_file.assert_not_awaited()


def test_only_an_intact_verified_draft_or_its_restored_baseline_is_accepted(case):
    from agentclaw.community.core.evolution_runs.control.publication import guard_draft
    from agentclaw.community.core.bot_genome.models import Provenance, ProvenanceKind

    c = case
    c.ctx.cfg.scopes = {"bot": "scope"}
    c.ctx.owned = lambda row: True
    c.ctx.journal.get = lambda scope, rid: (
        c.row if scope == "scope" and rid == c.row["id"] else None
    )
    c.revisions[c.candidate].revision.created_by = Provenance(
        ProvenanceKind.STRATEGY_RUN, "s@1", run_id=c.row["id"]
    )
    c.p["delivery"] = dict(
        status="draft",
        editor_verified=True,
        revision=c.candidate,
        parent_revision=c.base,
        publish_id=12,
        draft_publication_id=13,
    )
    pin = dict(
        editor_revision=c.candidate,
        documents=list(c.files),
        draft_id=13,
        publish_id=12,
        published_base=c.base,
    )
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected

    def check(editor=c.candidate, draft_id=13, base=c.base):
        exp = dict(
            publication=pin | dict(editor_revision=editor, draft_id=draft_id),
            draft_base=c.candidate,
            revision_ref=base,
        )
        guard_draft(c.ctx, c.bot, exp)
        return exp["publication"].get("intact_draft")

    assert check() == c.candidate
    c.p["spec"]["bot_experience"]["publication"] = {
        "clean_revision": "earlier-private-state"
    }
    assert check(c.base) is None  # restore compares with the current publication
    # Removing a document can make the remaining file subset look clean.
    # For the same delivery, the full released revision must still agree.
    c.p["spec"]["bot_experience"]["publication"] = {
        "published_base": "full-before-deletion"
    }
    with pytest.raises(Rejected):
        check(c.base)
    assert check(c.base, draft_id=14) is None
    c.p["spec"]["bot_experience"]["publication"] = {}

    c.p["delivery"]["parent_revision"] = "earlier-private-state"
    with pytest.raises(Rejected):
        check()
    c.p["delivery"]["parent_revision"] = c.base
    with pytest.raises(Rejected):
        check(draft_id=14)
    with pytest.raises(Rejected):
        check("changed-outside-scope", base="changed-outside-scope")
    c.ctx.owned = lambda row: False
    with pytest.raises(Rejected):
        check()


def test_legacy_merged_draft_checks_the_full_verified_revision(case):
    from agentclaw.community.core.bot_genome.models import (
        Provenance,
        ProvenanceKind,
        RevisionStatus,
    )
    from agentclaw.community.core.evolution_runs.control.publication import guard_draft
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected

    c = case
    c.ctx.cfg.scopes = {"bot": "scope"}
    c.ctx.owned = lambda row: True
    c.ctx.journal.get = lambda scope, rid: c.row if rid == c.row["id"] else None
    c.revisions["merged"] = NS(
        revision=NS(
            status=RevisionStatus.DRAFT,
            created_by=Provenance(ProvenanceKind.USER, "owner"),
            evidence=["eval:" + c.row["id"]],
        )
    )
    c.p["delivery"] = dict(
        status="draft",
        editor_verified=True,
        revision=c.candidate,
        draft_revision="merged",
        parent_revision=c.base,
        publish_id=12,
        draft_publication_id=13,
    )

    def check(editor, base, draft_id=13, publish_id=12):
        pin = dict(
            editor_revision=editor,
            draft_id=draft_id,
            publish_id=publish_id,
            published_base=c.base,
        )
        guard_draft(
            c.ctx, c.bot, dict(publication=pin, revision_ref=base, draft_base="merged")
        )
        return pin.get("intact_draft")

    # A mixed legacy revision does not establish who wrote the preexisting bytes.
    with pytest.raises(Rejected):
        check("merged", c.base)
    assert check(c.base, c.base, draft_id=14) is None
    assert check(c.base, c.base, publish_id=15) is None
    assert check(c.base, c.base) is None
    with pytest.raises(Rejected):
        check("outside-scope", "outside-scope")
    c.p["delivery"]["status"] = "rolled_back"
    with pytest.raises(Rejected):
        check("outside-scope", "outside-scope")


def test_pinned_documents_outside_the_patch_are_never_rewritten(case, tmp_path):
    from agentclaw.community.core.bot_genome.capture.capture import CapturedPersonaFile
    from agentclaw.community.core.evolution_runs.control.publication import freeze
    from tests.community.core.bot_genome.service_fixtures import World

    world = World(tmp_path)
    world.reader = case.reader
    case.reader.persona_files.side_effect = lambda bot: (
        CapturedPersonaFile("SAFETY.md", "unpublished rule\n"),
        CapturedPersonaFile("SOUL.md", "existing\n"),
    )
    release = tmp_path / "release"
    (release / "workspace").mkdir(parents=True)
    (release / "workspace/SAFETY.md").write_bytes(b"public rule\n")
    (release / "workspace/SOUL.md").write_bytes(b"public text\n")

    class Ports:
        registry = NS(get=lambda: world.registry)

        def published_workspace(self, bot):
            return 12, 7, 13, release

        def include_document(self, gene, rules):
            return gene.startswith("persona/")

    case.ctx.bots = Ports()
    captured = freeze(case.ctx, case.bot, {"allowed_genes": ["persona"]})
    assert captured["publication"]["documents"] == ["persona/SOUL.md"]
    assert world.registry.list_refs(case.bot) == []


@pytest.mark.parametrize(
    "manual", [None, "notes.md", "SOUL.md", "restore", "added.md", "guide.md"]
)
@pytest.mark.parametrize("narrow", [False, True])
@pytest.mark.parametrize("mode", ["strategy_and_eval", "strategy_only", "reevaluate"])
def test_three_deliveries_replace_only_an_intact_draft(
    case, tmp_path, manual, narrow, mode
):
    from dataclasses import asdict
    from agentclaw.community.core.evolution_runs.control.submissions import candidate_id
    from avernet_genome.patch_models import GenomePatch
    from avernet_genome.text_diff import unified_diff
    from agentclaw.community.core.bot_genome.models import (
        Provenance,
        ProvenanceKind,
        RevisionStatus,
        RunScope,
    )
    from agentclaw.community.core.evolution_runs.control.publication import (
        freeze,
        guard_draft,
    )
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected
    from agentclaw.community.core.evolution_runs.experience_exporter import (
        BotExperienceSnapshotSpec,
    )
    from tests.community.core.bot_genome.service_fixtures import World

    c = case
    world = World(tmp_path)
    world.reader = c.reader
    registry = world.registry
    root = tmp_path / "release"
    (root / "workspace/data").mkdir(parents=True)
    soul, notes = "persona/SOUL.md", "resources/data/notes.md"
    (root / "workspace/SOUL.md").write_bytes(c.files[soul])
    (root / "workspace/data/notes.md").write_bytes(c.files[notes])

    class Ports:
        def published_workspace(self, bot):
            return 12, 7, 13, root

        def include_document(self, gene, rules):
            return gene in rules

    c.ctx.bots = Ports()
    c.ctx.bots.registry = NS(get=lambda: registry)
    c.ctx.cfg.scopes = {"bot": "scope"}
    c.ctx.owned = lambda row: True
    rows = {}
    c.ctx.journal.get = lambda scope, rid: rows.get(rid)
    current = None
    steps = [(1, notes, "first\n"), (2, soul, "second\n"), (3, notes, "third\n")]
    if narrow:
        # A failed broad task is followed by a new source with a narrower
        # scope and the same proposed text. Its draft must point at the new winner.
        steps.insert(1, (0, soul, "second\n"))
    for index, gene, text in steps:
        if index == 3 and manual == "restore":
            c.data.update({"notes.md": c.files[notes], "SOUL.md": c.files[soul]})
        elif index == 3 and manual in ("added.md", "guide.md"):
            # Published documents now look clean, but the local skill was edited.
            c.data.update({"notes.md": c.files[notes], "SOUL.md": c.files[soul]})
            c.skill[manual] = b"manual\n"
        elif index == 3 and manual:
            c.data[manual] = b"manual\n"
        rules = (gene,) if narrow and index else (notes, soul)
        rid = f"run{index}"
        eid = rid if mode == "strategy_and_eval" else f"eval{index}"
        frozen = freeze(c.ctx, c.bot, dict(allowed_genes=rules))
        pin = frozen["publication"]
        exp = frozen | dict(draft_base=current)
        if manual and manual != "restore" and index == 3:
            with pytest.raises(Rejected) as err:
                guard_draft(c.ctx, c.bot, exp)
            assert err.value.code == "draft_edit_conflict"
            assert (c.data | c.skill)[manual] == b"manual\n"
            assert registry.get_revision(c.bot, "draft").revision.id == current
            return
        guard_draft(c.ctx, c.bot, exp)
        if current and not (index == 3 and manual == "restore"):
            assert pin["intact_draft"] == current
        snapshot = BotExperienceSnapshotSpec(
            **frozen,
            bot_id=c.bot.bot_id,
            entity_id=c.bot.entity_id,
            actor_id="owner",
            owner_id="owner",
            bot_type="service",
            draft_only=True,
            draft_base=current,
            allowed_genes=rules,
        )
        patch = GenomePatch.model_validate(
            dict(
                patch_schema=1,
                base=frozen["revision_ref"],
                ops=[
                    dict(
                        op="file.edit",
                        target=gene,
                        edits=[
                            dict(
                                kind="diff",
                                diff=unified_diff(c.files[gene].decode(), text),
                            )
                        ],
                    )
                ],
                rationale="improve",
                evidence=["eval:" + rid],
            )
        )
        candidate = asyncio.run(
            registry.commit_patch(
                c.bot,
                patch,
                created_by=Provenance(
                    ProvenanceKind.STRATEGY_RUN,
                    "test@1.0.0",
                    run_id=rid,
                    principal="owner",
                ),
                run=RunScope(rid, "test@1.0.0", rules),
                status=RevisionStatus.CANDIDATE,
            )
        ).revision.revision.id
        delivery = c.editor.apply(
            c.ctx,
            c.bot,
            snapshot,
            c.p["review"] | {"evaluation_id": eid},
            c.pair,
            candidate,
            patch.model_dump_json().encode(),
            resume=False,
            mark_applying=lambda: None,
        )
        if index == 0:
            before = dict(c.data)
            write = c.editor.write

            async def interrupt(bot, edit, data):
                await write(bot, edit, data)
                if data == edit.after:
                    raise OSError("lost acknowledgement")

            c.editor.write = interrupt
            with pytest.raises(Rejected) as err:
                asyncio.run(delivery)
            c.editor.write = write
            assert err.value.code == "draft_rolled_back"
            assert c.data == before
            assert registry.get_revision(c.bot, "draft").revision.id == current
            continue
        job = asyncio.run(delivery) | {"draft_publication_id": 13}
        current = registry.get_revision(c.bot, "draft").revision.id
        assert current == candidate == job["revision"]
        assert c.skill["guide.md"] == b"old\n"
        c.skills.upload_local_skill.assert_not_awaited()
        assert set(pin["documents"]) == set(rules)
        assert "draft_revision" not in job and "managed_documents" not in job
        if index == 2:
            assert c.data["notes.md"] == (b"first\n" if narrow else c.files[notes])
        spec = dict(
            bot_experience=asdict(snapshot),
            api={
                "mode": "strategy_only"
                if mode == "strategy_only"
                else "strategy_and_eval"
            },
        )
        payload = dict(
            spec=spec,
            candidate={"patch_sha256": str(index)},
            parent_revision=patch.base,
            candidate_revision=candidate,
        )
        rows[rid] = dict(
            id=rid,
            state="completed",
            payload=payload | {"delivery": job | {"evaluation_id": eid}},
        )
        if eid != rid:
            api = dict(
                mode="evaluation",
                parent_run_id=rid,
                candidate_id=candidate_id(rows[rid]),
            )
            rows[eid] = dict(
                id=eid,
                state="completed",
                payload=payload | {"spec": spec | {"api": api}},
            )
            if mode == "strategy_only":
                del rows[rid]["payload"]["candidate_revision"]
    assert c.data["notes.md"] == b"third\n"
    assert c.data["SOUL.md"] == (
        b"second\n" if narrow and manual != "restore" else c.files[soul]
    )
    assert (root / "workspace/data/notes.md").read_bytes() == c.files[notes]


@pytest.mark.parametrize("anchor", ["source", "evaluation"])
def test_separate_delivery_rejects_unbound_or_unowned_evidence(case, anchor):
    from agentclaw.community.core.evolution_runs.control.publication import (
        _delivery_source,
    )
    from agentclaw.community.core.evolution_runs.control.submissions import candidate_id

    c = case
    source = c.row | {"id": "source"}
    api = dict(
        mode="evaluation", parent_run_id="source", candidate_id=candidate_id(source)
    )
    data = c.p | {"spec": c.spec | {"api": api}}
    evaluation = dict(id="evaluation", state="completed", payload=data)
    rows = {"source": source, "evaluation": evaluation}
    job = dict(evaluation_id="evaluation", revision=c.candidate, parent_revision=c.base)
    c.p["delivery"] = job
    c.ctx.cfg.scopes = {"bot": "scope"}
    c.ctx.journal.get = lambda scope, rid: rows.get(rid)

    def resolve():
        return _delivery_source(c.ctx, anchor)

    c.ctx.owned = lambda row: True
    assert resolve() is c.p
    for denied in rows:
        c.ctx.owned = lambda row, key=denied: row["id"] != key
        assert resolve() is None
    c.ctx.owned = lambda row: True
    for record, key in [
        (job, "evaluation_id"),
        (api, "parent_run_id"),
        (api, "candidate_id"),
        (data, "candidate_revision"),
        (data, "parent_revision"),
        (data, "candidate"),
        (evaluation, "state"),
    ]:
        old = record[key]
        record[key] = "other"
        assert resolve() is None
        record[key] = old
    assert resolve() is c.p


def test_unpublished_local_assets_are_not_strategy_inputs_or_targets(case, tmp_path):
    from agentclaw.community.core.evolution_runs.control.bot_evaluation import (
        OpenClawBotEvaluation,
    )
    from agentclaw.community.core.evolution_runs.control.publication import (
        freeze,
        guard_draft,
    )
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected
    from tests.community.core.bot_genome.service_fixtures import World

    world = World(tmp_path)
    world.reader = case.reader
    root = tmp_path / "release"
    (root / "workspace").mkdir(parents=True)
    (root / "workspace/SOUL.md").write_bytes(case.data["SOUL.md"])

    class Ports(OpenClawBotEvaluation):
        def resolve(self, spec):
            return case.bot

        def open_pair(self, *args):
            raise AssertionError

        def published_workspace(self, bot):
            return 12, 7, 13, root

    case.ctx.bots = Ports(
        registry=NS(get=lambda: world.registry),
        chats=None,
        feedback=None,
        evaluator_ref="test@1",
        ttl_minutes=10,
        max_duration_s=600,
    )
    result = freeze(case.ctx, case.bot, dict(allowed_genes=["persona/SOUL.md"]))
    guard_draft(case.ctx, case.bot, result | {"draft_base": None})
    assert result["publication"]["documents"] == ["persona/SOUL.md"]
    from dataclasses import replace
    from agentclaw.community.core.evolution_runs.control.bot_workspace import (
        asset_paths,
    )
    from agentclaw.community.core.evolution_runs.control.bot_evaluation import (
        check_edits,
    )

    # Only one member of the local skill has a published counterpart.
    path = root / asset_paths("skills/demo/SKILL.md")[0]
    path.parent.mkdir(parents=True)
    path.write_bytes(case.skill["SKILL.md"])
    rules = ("persona/SOUL.md", "skills/demo")
    wide = freeze(case.ctx, case.bot, dict(allowed_genes=rules))
    guard_draft(case.ctx, case.bot, wide | {"draft_base": None})
    snapshot = replace(
        case.snapshot,
        **wide,
        allowed_genes=rules,
        include_sessions=False,
        include_feedback=False,
    )
    case.ctx.bots.export_to_input_dir(snapshot, tmp_path / "input")
    exported = tmp_path / "input/parent_genome/files"
    assert (exported / "skills/demo/SKILL.md").read_bytes() == case.skill["SKILL.md"]
    assert not (exported / "skills/demo/guide.md").exists()
    local = next(op for op in case.patch.ops if op.target == "skills/demo/guide.md")
    with pytest.raises(ValueError, match="outside frozen Bot scope"):
        check_edits(
            case.patch.model_copy(update={"ops": [local]}),
            {"id": case.base, "text_files": case.files},
            snapshot,
        )
    for target in ("resources/data/notes.md", "skills/demo/guide.md"):
        with pytest.raises(Rejected) as err:
            freeze(case.ctx, case.bot, dict(allowed_genes=[target]))
        assert err.value.code == "no_published_documents"
