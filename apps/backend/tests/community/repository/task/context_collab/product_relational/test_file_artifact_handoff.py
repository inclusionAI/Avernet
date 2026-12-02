"""Real SQL + HTTP: uploaded file IDs survive reporting and successor handoff."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.middleware import AvernetTenantMiddleware
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.core.errors import DomainError
from agentclaw.community.core.repository.implementations.task.task_artifact_repository import (
    TaskArtifactRepository,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_lifecycle import (
    apply_progress,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectFileService,
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    StageRolloutRow,
    EventRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    encode_snapshot,
)
from agentclaw.community.core.task.repository.models import TaskArtifactModel
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage_config import (
    TaskArtifactStorageConfig,
)
from agentclaw.community.core.task.task_context.task_artifact.task_artifact_object_storage import (
    InMemoryTaskArtifactObjectStoragePlugin,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.auth import AuthPlugin
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugins.local.auth import LocalAuth
from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeBot,
    LiveBots,
    FakeSender,
)

BASE = "/api/v1/collaboration/task/context_collab"


@pytest.fixture
def file_runtime(business, replanning_configs, request):
    h = business
    manual = request.param
    stages = h.stages.replace(
        "depends_on: []",
        f"need_manual_review: {str(manual).lower()}\n    depends_on: []",
    )
    TaskArtifactModel.__table__.create(h.engine)
    files = ContextCollabArtifactObjectFileService(
        TaskArtifactRepository(h.db),
        InMemoryTaskArtifactObjectStoragePlugin(),
        TaskArtifactStorageConfig(),
    )
    bot = FakeBot("z_design", ("z_design", "a_build"))
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for contract, instance in (
        (DatabasePlugin, h.db),
        (AuthPlugin, LocalAuth()),
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, bot),
        (NotifyMessagesProvider, FakeSender()),
        (ContextCollabArtifactObjectFileServiceProtocol, files),
    ):
        injector.binder.bind(contract, to=instance)
    service = injector.get(ProductProfileServiceProtocol)
    repository = injector.get(RolloutRepository)

    async def create():
        with actor_context_scope(h.owner):
            profile = await service.create_product_profile("file-handoff", stages)
            collet = await service.create_product_collet(profile.id, "write report")
            return repository.get_collet(collet.id)

    snapshot = asyncio.run(create())
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_middleware(AvernetTenantMiddleware)
    mount_collaboration_routers(app)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield SimpleNamespace(
            business=h,
            client=client,
            bot=bot,
            files=files,
            snapshot=snapshot,
            repository=repository,
            manual=manual,
        )


@pytest.mark.parametrize("file_runtime", [False, True], indirect=True)
def test_file_id_roundtrips_sql_queries_snapshots_and_download(file_runtime):
    h = file_runtime
    stage_id = h.snapshot.current().stages[0].stage_rollout_id
    payload = b"# actual uploaded report"
    response = h.client.post(
        BASE + "/artifacts/object-file",
        data={"stage_rollout_id": stage_id},
        files={"file": ("report.md", payload, "text/markdown")},
    )
    assert response.status_code == 200, response.text
    uploaded = response.json()["data"]
    artifact_id = uploaded["artifact_id"]
    content = {
        "storage_type": uploaded["content"]["storage_type"],
        "storage_path": uploaded["content"]["storage_id"],
        "file_name": uploaded["content"]["file_name"],
        "file_type": uploaded["content"]["file_type"],
        "file_content": "",
    }
    content["artifact_id"] = artifact_id
    artifact = {"type": "file", "name": "report", "content": content}
    event = {
        "type": "RUN_FINISHED" if h.manual else "ACCEPTANCE_SUCCEED",
        "stage_rollout_id": stage_id,
        "artifacts": [artifact],
        "acceptances": []
        if h.manual
        else [{"condition": "design accepted", "passed": True, "reason": "checked"}],
        "error_msg": "",
    }
    body = {"request_id": "file-report", "event": event}
    reported = h.client.post(BASE + "/events", json=body)
    assert reported.status_code == 200, reported.text
    assert reported.json()["data"]["accepted"] is True
    replay = h.client.post(BASE + "/events", json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["revision"] == reported.json()["data"]["revision"]
    with h.business.db.orm_session() as session:
        assert json.loads(session.get(StageRolloutRow, stage_id).artifacts) == [
            artifact
        ]
        progress = (
            session.query(EventRow)
            .filter_by(
                collet_stage_rollout_id=stage_id,
                event_kind="product_runtime.stage.progress",
            )
            .one()
        )
        assert json.loads(progress.payload)["event"] == event
    query = h.client.get(
        BASE + f"/collets/{h.snapshot.collet.id}/rollouts?all_rollout=false",
        headers={"x-user-id": "creator"},
    )
    assert query.status_code == 200, query.text
    assert query.json()["data"]["rollouts"][0]["stages"][0]["artifacts"] == [artifact]
    with actor_context_scope(h.business.owner):
        snapshot = h.repository.get_collet(h.snapshot.collet.id)
    encoded = encode_snapshot(snapshot)
    assert json.loads(encoded)["rollouts"][0]["stages"][0]["artifacts"] == [artifact]
    if h.manual:
        assert h.bot.send_message.await_count == 1
        review = {
            **event,
            "type": "ACCEPTANCE_SUCCEED",
            "artifacts": [],
            "acceptances": [
                {"condition": "design accepted", "passed": True, "reason": "reviewed"}
            ],
        }
        approved = h.client.post(
            BASE + "/events", json={"request_id": "file-review", "event": review}
        )
        assert approved.status_code == 200, approved.text
        with h.business.db.orm_session() as session:
            assert json.loads(session.get(StageRolloutRow, stage_id).artifacts) == [
                artifact
            ]
            reports = (
                session.query(EventRow)
                .filter_by(event_kind="product_runtime.stage.progress")
                .all()
            )
            assert any(json.loads(row.payload)["event"] == review for row in reports)
    assert h.bot.send_message.await_count == 2
    message = h.bot.send_message.await_args.kwargs["message"]
    assert "产物名称：report\n产物类型：file" in message
    assert "产物类型：document" not in message
    assert f"artifact_id：{artifact_id}" in message
    assert f"download-artifact --artifact-id {artifact_id}" in message
    download = h.client.get(BASE + f"/artifacts/{artifact_id}/content")
    assert download.status_code == 200, download.text
    assert download.content == payload


@pytest.mark.parametrize("file_runtime", [False], indirect=True)
def test_optimize_continues_session_but_hands_off_new_uploaded_file(file_runtime):
    h = file_runtime
    previous = h.snapshot.current().stages[0]
    current_id = previous.stage_rollout_id
    artifacts = []
    for generation in ("old", "new"):
        upload = h.client.post(
            BASE + "/artifacts/object-file",
            data={"stage_rollout_id": current_id},
            files={"file": ("report.md", generation.encode(), "text/markdown")},
        )
        assert upload.status_code == 200, upload.text
        uploaded = upload.json()["data"]
        artifact = {
            "type": "file",
            "name": "report",
            "content": {
                "artifact_id": uploaded["artifact_id"],
                "storage_type": uploaded["content"]["storage_type"],
                "storage_path": uploaded["content"]["storage_id"],
                "file_name": uploaded["content"]["file_name"],
                "file_type": uploaded["content"]["file_type"],
                "file_content": "",
            },
        }
        report = h.client.post(
            BASE + "/events",
            json={
                "request_id": f"file-{current_id}",
                "event": {
                    "type": "ACCEPTANCE_SUCCEED",
                    "stage_rollout_id": current_id,
                    "artifacts": [artifact],
                    "error_msg": "",
                    "acceptances": [
                        {
                            "condition": "design accepted",
                            "passed": True,
                            "reason": "checked",
                        }
                    ],
                },
            },
        )
        assert report.status_code == 200, report.text
        message = h.bot.send_message.await_args.kwargs["message"]
        assert f"download-artifact --artifact-id {uploaded['artifact_id']}" in message
        artifacts.append(artifact)
        if generation == "old":
            replan = h.client.post(
                BASE + f"/rollouts/{h.snapshot.current_rollout_id}/interactive",
                json={
                    "interactive_uuid": "optimize-files",
                    "interactive_context": "请补充遗漏内容",
                },
                headers={"x-user-id": "creator"},
            )
            assert replan.status_code == 200, replan.text
            assert replan.json()["data"]["type"] == "OPTIMIZE"
            with actor_context_scope(h.business.owner):
                new = h.repository.get_collet(h.snapshot.collet.id).current().stages[0]
            assert new.session_id == previous.session_id
            assert new.stage_rollout_id != current_id
            assert new.artifacts == []
            current_id = new.stage_rollout_id
    assert artifacts[0]["content"]["artifact_id"] not in message
    assert (
        artifacts[0]["content"]["storage_path"]
        != artifacts[1]["content"]["storage_path"]
    )
    with h.business.db.orm_session() as session:
        assert (
            json.loads(
                session.get(StageRolloutRow, previous.stage_rollout_id).artifacts
            )
            == artifacts[:1]
        )
        assert (
            json.loads(session.get(StageRolloutRow, current_id).artifacts)
            == artifacts[1:]
        )
    for artifact, generation in zip(artifacts, ("old", "new"), strict=True):
        download = h.client.get(
            BASE + f"/artifacts/{artifact['content']['artifact_id']}/content"
        )
        assert download.status_code == 200, download.text
        assert download.content == generation.encode()


@pytest.mark.parametrize("file_runtime", [False, True], indirect=True)
@pytest.mark.parametrize("empty_id", [False, True])
@pytest.mark.parametrize("artifact_type", ["file", "document"])
def test_new_file_report_requires_id_before_any_write_or_dispatch(
    file_runtime, empty_id, artifact_type
):
    h = file_runtime
    stage_id = h.snapshot.current().stages[0].stage_rollout_id
    content = {
        "storage_type": "object_file",
        "storage_path": "task-artifacts/000000_todo_task/report.md",
        "file_name": "report.md",
        "file_type": "text/markdown",
        "file_content": "",
    }
    if empty_id:
        content["artifact_id"] = ""
    artifact = {"type": artifact_type, "name": "report", "content": content}
    body = {
        "request_id": "new-file-report",
        "event": {
            "type": "RUN_FINISHED" if h.manual else "ACCEPTANCE_SUCCEED",
            "stage_rollout_id": stage_id,
            "artifacts": [
                {"type": "text", "name": "summary", "content": {"text": "done"}},
                artifact,
            ],
            "acceptances": []
            if h.manual
            else [
                {"condition": "design accepted", "passed": True, "reason": "checked"}
            ],
            "error_msg": "",
        },
    }
    with h.business.db.orm_session() as session:
        events_before = session.query(EventRow).count()
    sends_before = h.bot.send_message.await_count
    rejected = h.client.post(BASE + "/events", json=body)
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == 422000
    with h.business.db.orm_session() as session:
        stage = session.get(StageRolloutRow, stage_id)
        assert stage.status == "RUNNING"
        assert json.loads(stage.artifacts) == []
        assert json.loads(stage.acceptances) == []
        assert session.query(EventRow).count() == events_before
    with actor_context_scope(h.business.owner):
        assert (
            h.repository.get_collet(h.snapshot.collet.id).revision
            == h.snapshot.revision
        )
    assert h.bot.send_message.await_count == sends_before

    # The rejected request ID is not consumed. A real upload can fix and retry it.
    upload = h.client.post(
        BASE + "/artifacts/object-file",
        data={"stage_rollout_id": stage_id},
        files={"file": ("report.md", b"report", "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    uploaded = upload.json()["data"]
    content.update(
        artifact_id=uploaded["artifact_id"],
        storage_path=uploaded["content"]["storage_id"],
    )
    if artifact_type != "file":
        # A usable upload ID does not make an arbitrary report type valid.
        still_rejected = h.client.post(BASE + "/events", json=body)
        assert still_rejected.status_code == 422, still_rejected.text
        with h.business.db.orm_session() as session:
            assert session.query(EventRow).count() == events_before
            assert json.loads(session.get(StageRolloutRow, stage_id).artifacts) == []
        with actor_context_scope(h.business.owner):
            assert (
                h.repository.get_collet(h.snapshot.collet.id).revision
                == h.snapshot.revision
            )
        assert h.bot.send_message.await_count == sends_before
    artifact["type"] = "file"
    accepted = h.client.post(BASE + "/events", json=body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["data"]["accepted"] is True


@pytest.mark.parametrize("file_runtime", [False, True], indirect=True)
@pytest.mark.parametrize(
    "artifact_type,content_kind,with_id",
    [
        ("file", "file", False),
        ("document", "file", False),
        ("document", "file", True),
        ("text", "file", True),
        ("document", "text", False),
        ("doc", "link", False),
        ("file", "text", False),
    ],
)
def test_historical_artifact_remains_readable_and_receipt_replays(
    file_runtime, artifact_type, content_kind, with_id
):
    h = file_runtime
    stage_id = h.snapshot.current().stages[0].stage_rollout_id
    artifact = {
        "type": artifact_type,
        "name": "historical report",
        "content": {
            "storage_type": "object_file",
            "storage_path": "bucket/report.md",
            "file_name": "report.md",
            "file_type": "text/markdown",
            "file_content": "",
        },
    }
    if with_id:
        artifact["content"]["artifact_id"] = "task-art-legacy"
    if content_kind == "text":
        artifact["content"] = {"text": "historical report body"}
    elif content_kind == "link":
        artifact["content"] = {"link": "https://example.org/report", "desc": "report"}
    body = {
        "request_id": "historical-file-report",
        "event": {
            "type": "RUN_FINISHED" if h.manual else "ACCEPTANCE_SUCCEED",
            "stage_rollout_id": stage_id,
            "artifacts": [artifact],
            "acceptances": []
            if h.manual
            else [
                {"condition": "design accepted", "passed": True, "reason": "checked"}
            ],
            "error_msg": "",
        },
    }
    # Seed the exact stage evidence and receipt an older server already accepted.
    # This bypasses ingress, not the real SQL codec or receipt implementation.
    actor = ActorContext(h.business.owner.actor, "product_progress")
    with actor_context_scope(actor):
        snapshot = h.repository.get_collet(h.snapshot.collet.id)
        attempt = next(r.attempt for r in snapshot.records if r.stage_id == stage_id)
        event = ProgressEvent.from_dict(body["event"])
        apply_progress(snapshot, event)
        result = {
            "accepted": True,
            "stage_rollout_id": stage_id,
            "type": event.type.value,
            "revision": snapshot.revision + 1,
        }
        h.repository.save(
            snapshot,
            snapshot.revision,
            receipt=(
                body["request_id"],
                "progress",
                {
                    "event": body["event"],
                    "attempt": attempt,
                },
                actor,
                result,
            ),
        )
    query = h.client.get(
        BASE + f"/collets/{h.snapshot.collet.id}/rollouts?all_rollout=false",
        headers={"x-user-id": "creator"},
    )
    assert query.status_code == 200, query.text
    assert query.json()["data"]["rollouts"][0]["stages"][0]["artifacts"] == [artifact]
    with h.business.db.orm_session() as session:
        events_before = session.query(EventRow).count()
    sends_before = h.bot.send_message.await_count
    replay = h.client.post(BASE + "/events", json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"] == result
    # A different request is a new fact, not a replay exemption.
    rejected = h.client.post(BASE + "/events", json={**body, "request_id": "new-fact"})
    assert rejected.status_code == 422, rejected.text
    with h.business.db.orm_session() as session:
        assert session.query(EventRow).count() == events_before
    assert h.bot.send_message.await_count == sends_before
