"""Run the public queue, evidence checks, real patch/capture codecs and publication editor together."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from agentclaw.community.api.service_publication_facade import (
    ServicePublicationFacadeProtocol,
)
from agentclaw.community.core.evolution_runs.control.draft_jobs import current_receipt
from agentclaw.community.core.evolution_runs.control.service_draft_editor import (
    ServiceDraftEditor,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.errors import (
    ServiceContainerUpstreamError,
    ServicePublicationConflictError,
)
from agentclaw.community.core.service_bot.repository.models import BotPublishRecord
from agentclaw.community.core.task_queue.types import Retry

from .test_draft_editor import build, run, submit


@pytest.fixture
def case():
    c = asyncio.run(build())
    c.source = {
        "id": 15,
        "owner_id": c.bot.owner_id,
        "entity_id": c.bot.entity_id,
        "status": "ACTIVE",
    }
    c.live = BotPublishRecord(
        id=c.release.publish_id,
        version=c.release.version,
        source_bot_pk=15,
        source_bot_id=c.bot.bot_id,
        publish_bot_id="published",
        name="demo",
        owner_id=c.bot.owner_id,
        permission_owner=c.bot.owner_id,
        env=c.ctx.environment,
        status="success",
    )
    c.draft = c.live.model_copy(
        update={"id": 13, "version": 8, "last_pub_id": c.live.id, "status": "draft"}
    )
    c.rows = [c.live]
    c.records = Mock(spec=BotPublishRepositoryProtocol)
    c.records.list_by_source_bot.return_value = c.rows
    c.publications = Mock(spec=ServicePublicationFacadeProtocol)

    def upgrade(*args, **kwargs):
        c.rows.append(c.draft)
        c.source["status"] = "PENDING"
        return {"publication_id": c.draft.id, "version": c.draft.version}

    c.upgrade = c.publications.upgrade_publication
    c.upgrade.side_effect = upgrade
    c.worker.editor = lambda: ServiceDraftEditor(
        records=c.records,
        publications=c.publications,
        environment=c.ctx.environment,
        bot_record=lambda bot: c.source,
        release=c.editor.release,
        identity=c.identity,
        resources=c.resources,
        skills=c.skills,
        validator=c.validator,
        reader=c.reader,
        edit_locks=c.edit_locks,
        locks=c.locks,
    )
    return c


@pytest.mark.parametrize("collaborative", [False, True])
def test_create_restart_recheck_and_deliver_once(case, collaborative):
    if collaborative:
        case.edit_locks.get_lock.return_value = SimpleNamespace(
            is_owner=True,
            can_edit=True,
            need_lock=True,
            lock=SimpleNamespace(holder_user_id=case.bot.owner_id),
        )
    payload = submit(case)
    assert isinstance(case.worker.handle(payload), Retry)
    case.upgrade.assert_called_once_with("bot", 12, actor_id="owner", owner_id="owner")
    assert current_receipt(case.ctx, "run")["status"] == "upgrading"
    assert isinstance(case.worker.handle(payload), Retry)
    case.identity.update_bot_file.assert_not_awaited()
    case.registry.move_ref.assert_not_called()
    assert case.locks.release.call_count == 2
    case.source["status"] = "ACTIVE"
    receipt = run(case, payload)
    assert receipt["status"] == "draft" and receipt["editor_verified"]
    assert (receipt["publish_id"], receipt["version"]) == (12, 7)
    assert (receipt["draft_publication_id"], receipt["draft_version"]) == (13, 8)
    assert case.data["SOUL.md"] == b"new\n"
    assert case.refs == {"active": case.base, "draft": case.candidate}
    assert case.live.status == "success"
    assert run(case, payload) == receipt
    case.upgrade.assert_called_once()
    case.registry.move_ref.assert_called_once()


@pytest.mark.parametrize("holder", [None, "other"])
def test_collaboration_requires_owner_lock_before_upgrade(case, holder):
    case.edit_locks.get_lock.return_value = SimpleNamespace(
        is_owner=False,
        can_edit=True,
        need_lock=True,
        lock=SimpleNamespace(holder_user_id=holder) if holder else None,
    )
    receipt = run(case, submit(case))
    assert receipt["status"] == "failed"
    assert receipt["error_code"] == "edit_lock_required"
    case.upgrade.assert_not_called()
    case.registry.move_ref.assert_not_called()
    case.identity.update_bot_file.assert_not_awaited()


def test_reuse_only_matching_workshop_draft(case):
    case.rows.append(case.draft)
    assert run(case, submit(case))["draft_publication_id"] == 13
    case.records.list_by_source_bot.assert_called_with(15, "test")
    case.upgrade.assert_not_called()


@pytest.mark.parametrize(
    "change", ["owner", "lock", "release", "manual", "active", "evidence"]
)
def test_invalid_baseline_never_creates_a_version(case, change):
    payload = submit(case)
    if change == "owner":
        case.source["owner_id"] = "someone"
    elif change == "lock":
        case.edit_locks.get_lock.return_value.can_edit = False
    elif change == "release":
        case.release.version += 1
    elif change == "active":
        case.refs["active"] = "different"
    elif change == "manual":
        case.data["SOUL.md"] = b"mine"
    else:
        case.store.clear()
    assert run(case, payload)["status"] == "failed"
    case.upgrade.assert_not_called()
    case.registry.move_ref.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"status": "validating"},
        {"status": "failed"},
        {"last_pub_id": 11},
        {"env": "other"},
        {"source_bot_pk": 18},
        {"source_bot_id": "other"},
        {"version": 7},
    ],
)
def test_conflicting_successor_is_never_replaced(case, change):
    case.rows.append(case.draft.model_copy(update=change))
    assert run(case, submit(case))["status"] == "failed"
    case.upgrade.assert_not_called()
    case.identity.update_bot_file.assert_not_awaited()


@pytest.mark.parametrize(
    "change", ["lost", "edited", "failed", "advanced", "duplicate"]
)
def test_recheck_after_restart(case, change):
    payload = submit(case)
    assert isinstance(case.worker.handle(payload), Retry)
    case.source["status"] = "ACTIVE"
    if change == "lost":
        case.rows.pop()
    elif change == "edited":
        case.data["SOUL.md"] = b"mine"
    elif change == "failed":
        case.source["status"] = "FAILED"
    elif change == "advanced":
        case.draft.status = "building"
    else:
        case.rows.append(case.draft.model_copy(update={"id": 14, "version": 9}))
    assert run(case, payload)["status"] == "recovery_required"
    case.upgrade.assert_called_once()
    case.identity.update_bot_file.assert_not_awaited()
    case.registry.move_ref.assert_not_called()


def test_parallel_workshop_upgrade_is_rechecked(case):
    def concurrent(*args, **kwargs):
        case.rows.append(case.draft)
        raise ServicePublicationConflictError("already upgraded")

    case.upgrade.side_effect = concurrent
    payload = submit(case)
    assert isinstance(case.worker.handle(payload), Retry)
    assert run(case, payload)["draft_version"] == 8
    case.upgrade.assert_called_once()


def test_restart_error_does_not_write_files(case):
    case.upgrade.side_effect = ServiceContainerUpstreamError("sensitive error")
    result = run(case, submit(case))
    assert result["error_code"] == "draft_restart_failed"
    assert "sensitive" not in str(result)
    case.identity.update_bot_file.assert_not_awaited()


def test_replaced_publication_before_write_is_rejected(case):
    case.rows.append(case.draft)
    original = case.identity.read_identity_file.side_effect

    def replace(*args, **kwargs):
        case.draft.id += 1
        return original(*args, **kwargs)

    case.identity.read_identity_file.side_effect = replace
    assert run(case, submit(case))["status"] == "failed"
    case.identity.update_bot_file.assert_not_awaited()
    case.registry.move_ref.assert_not_called()


@pytest.mark.parametrize("failure", ["read", "lock", "expiry"])
def test_restart_failure_before_first_edit_allows_a_fresh_attempt(case, failure):
    payload = submit(case)
    assert isinstance(case.worker.handle(payload), Retry)
    case.source["status"] = "ACTIVE"
    held = case.locks.get.return_value
    if failure == "expiry":
        case.worker._expire(payload)
        receipt = current_receipt(case.ctx, "run")
    else:
        if failure == "read":
            case.records.list_by_source_bot.side_effect = OSError("transient")
        else:
            case.locks.get.return_value = None
        receipt = run(case, payload)
    assert receipt["status"] == "failed"
    case.registry.move_ref.assert_not_called()
    case.identity.update_bot_file.assert_not_awaited()
    case.resources.upload_file.assert_not_awaited()
    case.skills.upload_local_skill.assert_not_awaited()
    case.records.list_by_source_bot.side_effect = None
    case.locks.get.return_value = held
    retry = submit(case, "retry")
    assert retry["attempt"] != payload["attempt"]
    assert run(case, payload)["status"] == "queued"
    assert run(case, retry)["editor_verified"]
    case.upgrade.assert_called_once()
    case.registry.move_ref.assert_called_once()


def test_restart_wait_never_claims_a_manual_edit_as_its_own(case):
    payload = submit(case)
    assert isinstance(case.worker.handle(payload), Retry)
    case.source["status"] = "ACTIVE"
    case.data.update({"SOUL.md": b"new\n", "notes.md": b"new note\n"})
    case.skill["guide.md"] = b"new\n"
    case.skill["SKILL.md"] = case.skill["SKILL.md"].replace(b"old", b"new")
    receipt = run(case, payload)
    assert receipt["status"] == "recovery_required"
    case.identity.update_bot_file.assert_not_awaited()
    case.registry.move_ref.assert_not_called()


def test_concurrent_draft_during_upgrade_fence_is_rechecked(case, monkeypatch):
    payload = submit(case)
    record = case.ctx.journal.record_delivery

    def concurrent(row, receipt):
        result = record(row, receipt)
        if receipt["status"] == "upgrading":
            case.rows.append(case.draft)
        return result

    monkeypatch.setattr(case.ctx.journal, "record_delivery", concurrent)
    assert isinstance(case.worker.handle(payload), Retry)
    case.upgrade.assert_not_called()
    case.identity.update_bot_file.assert_not_awaited()
    assert run(case, payload)["editor_verified"]
    case.upgrade.assert_not_called()


@pytest.mark.parametrize(
    "initial,actual", [(None, 13), (14, 13), (13, None), (13, 13), (None, None)]
)
def test_pinned_successor(case, initial, actual):
    from agentclaw.community.core.evolution_runs.control.review import review_evidence

    case.spec["bot_experience"]["publication"] = dict(
        publish_id=12, version=7, draft_id=initial, editor_revision=case.base
    )
    case.p["review"]["evidence_sha256"] = review_evidence(case.ctx, case.row, case.row)
    if actual:
        case.rows.append(case.draft)
    payload = submit(case)
    if initial is actual is None:
        assert isinstance(case.worker.handle(payload), Retry)
        case.source["status"] = "ACTIVE"
    receipt = run(case, payload)
    if initial == actual:
        assert receipt["status"] == "draft"
    else:
        assert receipt["status"] == "failed"
        case.identity.update_bot_file.assert_not_awaited()
        case.upgrade.assert_not_called()


def test_successor_changed_while_restarting(case):
    from agentclaw.community.core.evolution_runs.control.review import review_evidence

    case.spec["bot_experience"]["publication"] = dict(
        publish_id=12, version=7, draft_id=None, editor_revision=case.base
    )
    case.p["review"]["evidence_sha256"] = review_evidence(case.ctx, case.row, case.row)
    payload = submit(case)
    assert isinstance(case.worker.handle(payload), Retry)
    assert current_receipt(case.ctx, "run")["successor"] == [13, 8]
    case.draft.id = 14
    case.source["status"] = "ACTIVE"
    assert run(case, payload)["status"] == "recovery_required"
    case.identity.update_bot_file.assert_not_awaited()


@pytest.mark.parametrize("failure", ["rollback", "restart"])
def test_retry_only_reuses_own_successor(case, failure):
    from agentclaw.community.core.evolution_runs.control.review import review_evidence
    from agentclaw.community.core.service_bot.services.publish_exceptions import (
        UpgradeDraftRestartError,
    )

    case.spec["bot_experience"]["publication"] = dict(
        publish_id=12, version=7, draft_id=None, editor_revision=case.base
    )
    case.p["review"]["evidence_sha256"] = review_evidence(case.ctx, case.row, case.row)
    payload = submit(case)
    if failure == "restart":

        def create_and_fail(*args, **kwargs):
            case.rows.append(case.draft)
            raise ServiceContainerUpstreamError("error") from UpgradeDraftRestartError(
                case.draft
            )

        case.upgrade.side_effect = create_and_fail
        assert run(case, payload)["status"] == "failed"
    else:
        assert isinstance(case.worker.handle(payload), Retry)
        case.source["status"] = "ACTIVE"
        upload = case.resources.upload_file.side_effect
        case.resources.upload_file.side_effect = RuntimeError("failure")
        assert run(case, payload)["status"] == "rolled_back"
        case.resources.upload_file.side_effect = upload
    assert run(case, submit(case, "again"))["status"] == "draft"
    case.upgrade.assert_called_once()
