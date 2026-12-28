"""Exercise the editor and durable queue with real capture, patch and Skill package codecs."""

import asyncio
from dataclasses import replace
from .test_mounted_http import api as api
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from avernet_genome.patch_models import GenomePatch
from avernet_genome.text_diff import unified_diff

from agentclaw.community.core.bot_genome.canonical import revision_id
from agentclaw.community.core.bot_genome.capture import (
    CapturedFile,
    CapturedPersonaFile,
    CapturedResource,
    CapturedSkill,
    SkillOrigin,
    capture_spec,
)
from agentclaw.community.core.bot_genome.models import BotRef, RevisionStatus
from agentclaw.community.core.bot_genome.patch.ops import apply_patch
from agentclaw.community.core.bot_genome.registry import DEFAULT_POLICY
from agentclaw.community.core.evolution_runs.control.delivery import deliver
from agentclaw.community.core.evolution_runs.control.draft_editor import (
    Content,
    DraftEditor,
)
from agentclaw.community.core.evolution_runs.control.draft_jobs import (
    DraftWorker,
    current_receipt,
)
from agentclaw.community.core.evolution_runs.control.objects import digest, encode
from agentclaw.community.core.evolution_runs.control.protocols import Actor, Rejected
from agentclaw.community.core.evolution_runs.control.review import review_evidence
from agentclaw.community.core.evolution_runs.control.submissions import candidate_id
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
    genome_text_files,
)
from agentclaw.community.core.skill_center.services.skill_parser import SkillParser
from agentclaw.community.core.skill_center.skill_package import SkillPackageValidator
from agentclaw.community.core.task_queue.types import Complete, Retry


@pytest.fixture
def case():
    return asyncio.run(build())


async def build():
    bot = BotRef(
        entity_id="staff_owner",
        bot_id="bot",
        owner_id="owner",
        engine_type="openclaw",
        bot_type="service",
    )
    validator = SkillPackageValidator(SkillParser())
    data = {"SOUL.md": b"old\n", "notes.md": b"old note\n"}
    skill = {
        "SKILL.md": b"---\nname: demo\ndescription: Demo skill\n---\nold\n",
        "assets/demo.bin": b"\xff\x00",
        "guide.md": b"old\n",
    }
    reader = AsyncMock()
    reader.refusal.return_value = None
    reader.script_body.return_value = None
    reader.mcp_servers.return_value = ()
    reader.persona_files.side_effect = lambda b: (
        CapturedPersonaFile("SOUL.md", data["SOUL.md"].decode()),
    )
    reader.resources.side_effect = lambda b: (
        CapturedResource(
            "data/notes.md", (CapturedFile("notes.md", data["notes.md"]),)
        ),
    )
    reader.skills.side_effect = lambda b: (
        CapturedSkill(
            "demo",
            SkillOrigin.LOCAL,
            files=tuple(CapturedFile(k, v) for k, v in skill.items()),
        ),
    )
    observed = await capture_spec(reader, bot, validator=validator)
    blobs = dict(observed.writes)
    base = revision_id(observed.spec, DEFAULT_POLICY)
    files = genome_text_files(observed.spec, blobs.__getitem__)
    ops = [
        dict(
            op="file.edit",
            target=path,
            edits=[
                dict(
                    kind="diff",
                    diff=unified_diff(
                        value.decode(), value.decode().replace("old", "new")
                    ),
                )
            ],
        )
        for path, value in files.items()
    ]
    patch = GenomePatch.model_validate(
        dict(
            patch_schema=1,
            base=base,
            ops=ops,
            rationale="improve",
            evidence=["episode:1"],
        )
    )
    raw = patch.model_dump_json().encode()
    registry = Mock()
    registry.read_content.side_effect = lambda b, k: blobs[k]
    outcome = apply_patch(observed.spec, patch.ops, Content(registry, bot))
    blobs.update(outcome.writes)
    candidate = revision_id(outcome.spec, DEFAULT_POLICY)
    revisions = {
        base: NS(spec=observed.spec, policy=DEFAULT_POLICY, revision=NS(id=base)),
        candidate: NS(
            spec=outcome.spec,
            policy=DEFAULT_POLICY,
            revision=NS(id=candidate, parent=base, status=RevisionStatus.CANDIDATE),
        ),
    }
    registry.get_revision.side_effect = lambda b, k: revisions[k]
    refs = {"active": base}
    registry.list_refs.side_effect = lambda b: [
        NS(name=k, revision=v) for k, v in refs.items()
    ]
    registry.move_ref.side_effect = lambda b, update, **kw: refs.update(draft=candidate)
    snapshot = BotExperienceSnapshotSpec(
        bot_id="bot",
        entity_id=bot.entity_id,
        owner_id="owner",
        actor_id="owner",
        bot_type="service",
        draft_only=True,
        allowed_genes=tuple(files),
        revision_ref=base,
        active_base=base,
    )
    identity, resources, skills = AsyncMock(), AsyncMock(), AsyncMock()

    def persona(et, eid, bid, path, text, owner, *, engine_type, stage):
        assert stage == "draft" and owner == "owner"
        data[path] = text.encode()

    identity.update_bot_file.side_effect = persona
    identity.read_identity_file.side_effect = lambda et, eid, bid, path, owner, **kw: (
        data[path].decode()
    )
    resources.read_file.side_effect = lambda **kw: data["notes.md"]
    resources.upload_file.side_effect = lambda **kw: data.update(
        {kw["filename"]: kw["data"]}
    )
    skills.export_installed_package.side_effect = lambda **kw: (
        validator.validate_directory(list(skill.items())).canonical_zip
    )
    skills.upload_local_skill.side_effect = lambda **kw: skill.update(
        validator.validate_zip(kw["package"]).files
    )
    locks, edit_locks = Mock(), Mock()
    locks.acquire.return_value = locks.get.return_value = NS(lock_token="token")
    edit_locks.get_lock.return_value = NS(
        is_owner=False, can_edit=True, need_lock=False, lock=None
    )
    release = NS(publish_id=12, version=7)
    editor = DraftEditor(
        identity=identity,
        resources=resources,
        skills=skills,
        reader=reader,
        validator=validator,
        locks=locks,
        edit_locks=edit_locks,
        release=lambda b: release,
        bot_record=lambda b: b,
    )
    pair = {
        "parent": {"revision": base},
        "candidate": {"revision": candidate},
        **vars(release),
    }
    from agentclaw.community.core.evolution_runs.control.cases import conditions

    cases = [{"prompt": "Test", "keywords": ["ok"]}]
    sha = conditions(cases)
    report = dict(
        comparison_mode="paired",
        comparable=True,
        conditions_sha256=sha,
        scheduled=1,
        scored=1,
        unknown_count=0,
        policy_violations=0,
    )
    spec = dict(
        bot_experience=asdict(snapshot),
        api={"request": {"evaluation": {"profile_ref": "bot-keywords@1.0.0"}}},
        bot_eval_cases=cases,
        conditions_sha256=sha,
    )
    p = dict(
        spec=spec,
        candidate={"patch_sha256": "sha256:" + digest(raw)},
        candidate_revision=candidate,
        parent_revision=base,
        gate={"verdict": "PASS"},
        comparison=report,
        bot_eval_pair=pair,
        evidence={},
    )
    row = dict(id="run", state="completed", payload=p)
    root = "rsi/runs/run/"
    store = {root + "output/candidate/genome_patch.json": raw}
    for name, value in (("pair", pair), ("comparison", report)):
        path = "evaluation/" + name + ".json"
        store[root + "eval/output/" + path] = encode(value)
        p["evidence"][path] = "sha256:" + digest(encode(value))
    objects = {
        "bot-profiles/bp_" + sha: {
            "profile_id": "bp_" + sha,
            "conditions_sha256": sha,
            "status": "approved",
            "evaluation": {"profile_ref": "bot-keywords@1.0.0", "cases": cases},
        }
    }

    def write(key, value, immutable=False):
        assert not immutable or key not in objects
        objects[key] = value

    def save(row, receipt):
        row["payload"]["delivery"] = receipt
        return row

    queue = Mock()
    ctx = NS(
        actor=Actor("tenant", "owner"),
        environment="test",
        ownership={"tenant": "tenant", "owner": "owner", "environment": "test"},
        bots=NS(registry=NS(get=lambda: registry)),
        resolve_bot=lambda s: bot,
        objects=NS(read=lambda key, optional=False: objects.get(key), write=write),
        registry=NS(read=store.get),
        row=lambda rid: row,
        journal=NS(record_delivery=save),
        draft_queue=lambda: queue,
        cfg=NS(),
    )
    p["review"] = dict(
        operator="owner",
        reason="ok",
        candidate_id=candidate_id(row),
        decision="approve",
        evaluation_id="run",
        evidence_sha256=review_evidence(ctx, row, row),
    )
    service = NS(tenant="tenant", environment="test", context=lambda actor: ctx)
    worker = DraftWorker(
        handlers=Mock(), service=lambda: service, editor=lambda: editor
    )
    return NS(**locals())


def submit(c, key="key"):
    job = deliver(c.ctx, c.row, "apply", key)
    assert job["status"] == "queued"
    return c.queue.enqueue.call_args.args[1]


def run(c, payload):
    assert isinstance(c.worker.handle(payload), Complete)
    return current_receipt(c.ctx, "run")


def test_disabled_profile_blocks_queued_draft(case):
    payload = submit(case)
    case.objects["bot-profiles/bp_" + case.spec["conditions_sha256"]]["status"] = (
        "disabled"
    )
    result = run(case, payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "approval_not_ready"
    case.registry.move_ref.assert_not_called()
    case.identity.update_bot_file.assert_not_called()
    case.skills.upload_local_skill.assert_not_called()
    case.resources.upload_file.assert_not_called()


def test_verified_draft_and_redelivery(case):
    payload = submit(case)
    assert case.data["SOUL.md"] == b"old\n"
    assert set(payload) == {
        "run_id",
        "owner",
        "tenant",
        "environment",
        "attempt",
        "review_digest",
    }
    result = run(case, payload)
    assert (
        result["status"] == "draft"
        and result["editor_verified"]
        and result["assets"] == 3
    )
    assert case.refs == {"active": case.base, "draft": case.candidate}
    assert (
        case.skill["assets/demo.bin"] == b"\xff\x00"
        and case.skill["guide.md"] == b"new\n"
    )
    assert case.data == {"SOUL.md": b"new\n", "notes.md": b"new note\n"}
    assert run(case, payload) == deliver(case.ctx, case.row, "apply", "again") == result
    case.skills.upload_local_skill.assert_awaited_once()
    case.registry.move_ref.assert_called_once()
    case.locks.release.assert_called_once()


@pytest.mark.parametrize(
    "reason",
    ["lock", "release", "draft", "owner", "review", "patch", "evidence", "active"],
)
def test_conflict_without_writes(case, reason):
    payload = submit(case)
    if reason == "lock":
        case.edit_locks.get_lock.return_value = NS(
            is_owner=True,
            can_edit=True,
            need_lock=True,
            lock=NS(holder_user_id="other"),
        )
    elif reason == "release":
        case.release.version += 1
    elif reason == "draft":
        case.data["notes.md"] = b"unpublished edit"
    elif reason == "owner":
        case.ctx.resolve_bot = lambda s: NS(owner_id="other", bot_type="service")
    elif reason == "review":
        case.p["review"]["reason"] = "new decision"
    elif reason == "active":
        case.refs["active"] = "other"
    else:
        path = (
            "output/candidate/genome_patch.json"
            if reason == "patch"
            else "eval/output/evaluation/pair.json"
        )
        case.store[case.root + path] = b"{}"
    assert run(case, payload)["status"] == "failed"
    case.registry.move_ref.assert_not_called()
    case.identity.update_bot_file.assert_not_called()
    case.skills.upload_local_skill.assert_not_called()
    case.resources.upload_file.assert_not_called()


@pytest.mark.parametrize("intervening", [False, True])
def test_compensation_after_lost_response(case, intervening):
    original = case.data.copy(), case.skill.copy()
    payload = submit(case)

    def fail(**kw):
        case.skill.update(case.validator.validate_zip(kw["package"]).files)
        if case.skill["guide.md"] == b"new\n":
            if intervening:
                case.data["SOUL.md"] = b"human"
            raise TimeoutError

    case.skills.upload_local_skill.side_effect = fail
    result = run(case, payload)
    assert result["status"] == ("recovery_required" if intervening else "rolled_back")
    if intervening:
        assert case.data["SOUL.md"] == b"human"
    else:
        assert (case.data, case.skill) == original
    case.registry.move_ref.assert_not_called()
    case.locks.release.assert_called_once()


def test_busy_and_give_up(case):
    payload = submit(case)
    case.locks.acquire.return_value = None
    assert isinstance(case.worker.handle(payload), Retry)
    case.worker.on_give_up(NS(payload=payload))
    assert current_receipt(case.ctx, "run")["error_code"] == "draft_task_expired"
    case.registry.move_ref.assert_not_called()


def test_retry_after_unknown_enqueue_and_stale_jobs(case):
    case.queue.enqueue.side_effect = TimeoutError
    with pytest.raises(Rejected, match="draft_queue_unavailable"):
        deliver(case.ctx, case.row, "apply", "key")
    first = case.queue.enqueue.call_args
    case.queue.enqueue.side_effect = None
    payload = submit(case)
    assert case.queue.enqueue.call_args == first
    case.release.version += 1
    assert run(case, payload)["status"] == "failed"
    case.release.version -= 1
    second = submit(case, "retry")
    assert second["attempt"] != payload["attempt"]
    assert run(case, payload)["status"] == "queued"
    assert run(case, second)["status"] == "draft"
    case.identity.update_bot_file.assert_awaited_once()


def test_worker_recovers_after_editor_commit_before_receipt(case):
    payload = submit(case)

    def lose_receipt(row, value):
        if value["status"] == "draft":
            raise TimeoutError
        return case.save(row, value)

    case.ctx.journal.record_delivery = lose_receipt
    assert isinstance(case.worker.handle(payload), Retry)
    assert current_receipt(case.ctx, "run")["status"] == "applying"
    case.ctx.journal.record_delivery = case.save
    assert run(case, payload)["editor_verified"]
    case.registry.move_ref.assert_called_once()
    case.skills.upload_local_skill.assert_awaited_once()


def test_partial_crash_requires_inspection(case):
    payload = submit(case)
    case.p["delivery"] = current_receipt(case.ctx, "run") | {"status": "applying"}
    case.data["SOUL.md"] = b"new\n"
    assert run(case, payload)["status"] == "recovery_required"
    assert (
        deliver(case.ctx, case.row, "apply", "retry")["status"] == "recovery_required"
    )
    case.registry.move_ref.assert_not_called()
    case.skills.upload_local_skill.assert_not_called()


def test_legacy_receipt_is_not_editor_proof(case):
    case.objects["deliveries/run"] = {"status": "draft", "revision": case.candidate}
    from agentclaw.community.core.evolution_runs.control.draft_jobs import import_legacy

    import_legacy(case.ctx, case.row)
    case.objects.pop("deliveries/run")
    assert deliver(case.ctx, case.row, "apply", "key")["status"] == "reference_only"
    assert current_receipt(case.ctx, "run")["status"] == "reference_only"
    case.queue.enqueue.assert_not_called()


def test_lost_lock_does_not_rewrite_another_editors_files(case):
    payload = submit(case)

    def take_lock(et, eid, bid, path, text, owner, *, engine_type, stage):
        case.locks.get.return_value = NS(lock_token="other")
        case.data[path] = text.encode()

    case.identity.update_bot_file.side_effect = take_lock
    assert run(case, payload)["status"] == "recovery_required"
    case.identity.update_bot_file.assert_awaited_once()
    case.registry.move_ref.assert_not_called()


def test_unauthorized_task_cannot_open_editor(case):
    payload = submit(case)
    from agentclaw.community.core.task_queue.types import Fail

    assert isinstance(case.worker.handle(payload | {"tenant": "other"}), Fail)
    case.locks.acquire.assert_not_called()


def test_failed_cas_restores_all_changes(case):
    before = case.data.copy(), case.skill.copy()
    case.registry.move_ref.side_effect = RuntimeError
    result = run(case, submit(case))
    assert result["status"] == "rolled_back"
    assert (case.data, case.skill) == before
    assert case.refs == {"active": case.base}


def test_owner_http_review_apply_and_status(api, case):
    service = api.service
    api.caller.user_id = "owner"
    service.cfg = replace(
        api.policy,
        operators=frozenset({"owner"}),
    )
    api.bots.resolve.return_value = case.bot
    api.bots.registry.get.return_value = case.registry
    service.draft_queue = lambda: case.queue
    case.worker.service = lambda: service
    api.storage.update(case.store)
    from agentclaw.community.core.evolution_runs.control.protocols import Actor

    ctx = service.context(Actor(service.tenant, "owner"))
    for key, value in case.objects.items():
        ctx.objects.write(key, value)
    case.spec["api"].update(
        owner="owner", tenant=service.tenant, environment=service.environment
    )
    case.p.pop("review")
    api.journal["run"] = case.row | {"scope": next(iter(service.cfg.scopes.values()))}
    api.journal.record_delivery = case.save
    api.journal.record_review = lambda row, doc: row["payload"].setdefault(
        "review", doc
    )
    root = "/runs/run"
    api.request("POST", root + ":apply", status=409, json={})
    case.queue.enqueue.assert_not_called()
    api.request(
        "POST",
        root + "/review",
        json=dict(
            decision="approve",
            reason="verified",
            candidate_id=candidate_id(case.row),
            evaluation_id="run",
        ),
    )
    assert api.request("GET", root + "/delivery")["status"] == "not_started"
    job = api.request("POST", root + ":apply", key="apply", json={})
    assert job["status"] == "queued"
    assert api.request("POST", root + ":apply", key="apply", json={}) == job
    case.queue.enqueue.assert_called_once()
    assert isinstance(
        case.worker.handle(case.queue.enqueue.call_args.args[1]), Complete
    )
    result = api.request("GET", root + "/delivery")
    assert result["status"] == "draft" and result["delivery"]["editor_verified"]
    assert result["delivery"]["revision"] == case.candidate
    assert case.refs["active"] == case.base


def test_queued_draft_waits_for_fenced_journal_after_downgrade(case):
    payload = submit(case)
    case.ctx.journal = NS()
    assert isinstance(case.worker.handle(payload), Retry)
    case.worker.on_give_up(NS(payload=payload))
    assert current_receipt(case.ctx, "run")["status"] == "queued"
    case.identity.update_bot_file.assert_not_called()
    case.registry.move_ref.assert_not_called()
