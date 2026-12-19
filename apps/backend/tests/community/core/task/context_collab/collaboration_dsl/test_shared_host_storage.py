"""Native shared Event/TaskArtifact persistence, isolation and rollback evidence."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json

import pytest
from sqlalchemy import event, inspect

from agentclaw.community.core.repository.implementations.task.task_artifact_repository import (
    TaskArtifactRepository,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.artifacts import (
    HostArtifacts,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.journal import (
    HostJournal,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.storage import (
    CollaborationStorage,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    EventRow,
)
from agentclaw.community.core.task.repository.models import TaskArtifactModel
from agentclaw.community.core.task.task_context.task_artifact.models import TextContent
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from .host_fixtures import production as production, upload
from .test_production_host import create, active
from .fixtures import inline


@pytest.mark.asyncio
async def test_operation_journal_is_append_only_scoped_and_reconstructed(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    statements = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(h.engine, "before_cursor_execute", capture)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: h.journal.reserve(
                        "concurrent", "dispatch", {"test": True}, collet_id=collet.id
                    ),
                    range(8),
                )
            )
        assert results.count(True) == 1
        h.journal.update("concurrent", collet.id, progress={"run_id": "original"})
        h.journal.update(
            "concurrent", collet.id, result={"route": {"run_id": "original"}}
        )
        h.journal.update(
            "concurrent", collet.id, result={"route": {"run_id": "original"}}
        )
        restored = HostJournal(h.storage).get("concurrent", collet.id)
        assert restored["status"] == "COMPLETED"
        assert restored["progress"] == {"run_id": "original"}
        with pytest.raises(Conflict):
            h.journal.update(
                "concurrent", collet.id, progress={"run_id": "replacement"}
            )
        with pytest.raises(Conflict):
            h.journal.reserve(
                "concurrent", "dispatch", {"test": False}, collet_id=collet.id
            )
        with avernet_tenant_scope("other-tenant"):
            with pytest.raises(Invalid):
                h.journal.get("concurrent", collet.id)
    finally:
        event.remove(h.engine, "before_cursor_execute", capture)
    assert not any(
        s.lstrip().upper().startswith(("UPDATE", "DELETE")) for s in statements
    )
    with h.storage.transaction() as session:
        events = (
            h.storage.query(session, EventRow)
            .filter(EventRow.event_id.startswith(h.journal._key("concurrent")))
            .all()
        )
        assert len(events) == 3  # reserve + progress + completed; replay adds nothing
        assert all(
            e.event_kind.startswith("collaboration_dsl.host_operation.") for e in events
        )
        assert len({e.collab_context_id for e in events}) == 1
    assert "ac_context_collab_host_operation" not in inspect(h.engine).get_table_names()


@pytest.mark.asyncio
async def test_artifact_reuses_existing_manifest_and_same_scope_provenance(
    production, monkeypatch
):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    dispatch = active(h, collet)
    artifact = await upload(h, collet, dispatch, "bot-a")
    repo = TaskArtifactRepository(h.storage.db)
    record = repo.get_by_artifact_id(artifact["artifact_id"])
    assert record is not None
    assert len(record.artifact_id) == 32
    assert record.task_id == dispatch["task_id"]
    assert record.attempt == dispatch["attempt_no"]
    assert (
        record.scope_session_id == dispatch["members"]["bot-a"]["route"]["session_id"]
    )
    assert isinstance(record.content, TextContent)
    assert record.content.text == "一心一意 → 意气风发"
    assert repo.list_by_task(record.task_id)[0] == record
    assert h.journal.artifact(record.artifact_id, collet.id)["creator_bot"] == "bot-a"
    other_profile = await h.facade.create_product_profile(
        "other-collet", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    other = await h.facade.create_product_collet(
        other_profile.id, "different objective"
    )
    with pytest.raises(Invalid, match="artifact_not_found"):
        h.journal.artifact(record.artifact_id, other.id)
    with avernet_tenant_scope("other-tenant"):
        with pytest.raises(Invalid):
            h.journal.artifact(record.artifact_id, collet.id)
    monkeypatch.setenv(
        "SERVER_ENV", "prod" if h.storage.axes()["env"] != "prod" else "dev"
    )
    with pytest.raises(Invalid):
        h.journal.artifact(record.artifact_id, collet.id)
    assert "ac_context_collab_task_artifact" not in inspect(h.engine).get_table_names()


@pytest.mark.asyncio
async def test_same_request_artifact_concurrency_is_atomic_without_new_unique_index(
    production,
):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    dispatch = active(h, collet)
    args = (
        collet.id,
        dispatch["task_id"],
        dispatch["dispatch_id"],
        "bot-a",
        "same",
        "result",
        "real result",
    )
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = await asyncio.to_thread(
            lambda: list(pool.map(lambda _: h.journal.put_artifact(*args), range(8)))
        )
    assert len({r["artifact_id"] for r in results}) == 1
    with h.storage.transaction() as session:
        assert session.query(TaskArtifactModel).count() == 1
        assert (
            h.storage.query(session, EventRow)
            .filter_by(event_kind="collaboration_dsl.artifact_registered")
            .count()
            == 1
        )
    with pytest.raises(Conflict):
        h.journal.put_artifact(*args[:-1], "changed result")


@pytest.mark.asyncio
async def test_failed_artifact_commit_rolls_back_manifest_and_provenance(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    dispatch = active(h, collet)

    class CommitFailureDatabase:
        @contextmanager
        def transactional_orm_session(self):
            with h.storage.db.transactional_orm_session() as session:
                yield session
                raise RuntimeError("commit unavailable")

    store = HostArtifacts(
        CollaborationStorage(CommitFailureDatabase(), h.storage.authorization)
    )
    with pytest.raises(RuntimeError, match="commit unavailable"):
        store.put(
            collet.id,
            dispatch["task_id"],
            dispatch["dispatch_id"],
            "bot-a",
            "failed",
            "result",
            "actual content",
        )
    with h.storage.transaction() as session:
        assert session.query(TaskArtifactModel).count() == 0
        assert (
            h.storage.query(session, EventRow)
            .filter_by(event_kind="collaboration_dsl.artifact_registered")
            .count()
            == 0
        )


@pytest.mark.asyncio
async def test_unregistered_or_tampered_shared_manifest_is_never_accepted(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    dispatch = active(h, collet)
    artifact = await upload(h, collet, dispatch, "bot-a")
    with h.storage.transaction(write=True) as session:
        row = (
            session.query(TaskArtifactModel)
            .filter_by(artifact_id=artifact["artifact_id"])
            .one()
        )
        row.content = json.dumps(
            {"kind": "text", "text": "forged", "is_final_artifact": "false"}
        )
    with pytest.raises(Invalid, match="corrupt"):
        h.journal.artifact(artifact["artifact_id"], collet.id)
    with pytest.raises(Invalid, match="artifact_not_found"):
        h.journal.artifact("0" * 32, collet.id)
