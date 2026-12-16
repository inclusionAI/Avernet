"""Disposable persisted projections in the Backend service-api test database."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

import pytest

TASKS = "/openapi/v1/collaboration/tasks"
TODOS = TASKS + "/todos"
CONTEXTS = "/openapi/v1/collaboration/task/context_collab"
SPACES = "/openapi/v1/bots/spaces"


@pytest.fixture
def projection_snapshot(world, resource_registry):
    """Restore the case's own in-memory SQLite store before checking absence."""
    database = world.database

    def save(resource_id, verify_absent):
        snapshot = sqlite3.connect(":memory:", check_same_thread=False)

        def restore():
            try:
                with database.orm_session() as session:
                    target = session.connection().connection.driver_connection
                    assert target is driver, "The case's SQLite connection changed"
                    snapshot.backup(target)
                verify_absent()
            finally:
                snapshot.close()

        try:
            with database.orm_session() as session:
                connection = session.connection()
                assert connection.engine.url.database in (None, "", ":memory:")
                driver = connection.connection.driver_connection
                assert isinstance(driver, sqlite3.Connection)
                driver.backup(snapshot)
        except BaseException:
            snapshot.close()
            raise

        resource_registry.register("isolated projection snapshot", resource_id, restore)
        return database

    return save


@pytest.fixture
def completed_collaboration(signed_api, projection_snapshot, e2e_recorder):
    from agentclaw.community.core.task.repository.models import (
        TaskInfoModel,
        TaskNodeModel,
        TaskNodeRunInfoModel,
        TaskTrajectoryEventModel,
    )

    call, owner = signed_api
    task_id = "task-" + e2e_recorder.case_run_id
    session_id = "session-" + e2e_recorder.case_run_id

    def absent():
        # These reads query the restored store. The case's injector owns the dashboard cache.
        assert call("GET", "/api/v1/collaboration/tasks/artifacts", query={"task_id": task_id}) == []
        assert call("GET", "/api/v1/collaboration/tasks/list", query={"task_ids": task_id}) == []
        assert call("GET", TASKS + "/list", query={"task_ids": task_id}) == []
        assert (
            call("GET", TASKS + "/by_session", query={"session_id": session_id})[
                "items"
            ]
            == []
        )

    database = projection_snapshot(task_id, absent)
    spec = json.dumps({"goal": {"objective": task_id}, "context": {"title": task_id}})
    with database.transactional_orm_session() as session:
        session.add_all(
            [
                TaskInfoModel(
                    task_id=task_id,
                    source_type="api",
                    owner_user_id=owner,
                    owner_bot_id="fixture",
                    task_spec=spec,
                    status="SUCCESS",
                    graph_run_id=task_id,
                ),
                TaskNodeModel(
                    task_id=task_id, node_id=task_id, task_spec=spec, status="SUCCESS"
                ),
                TaskNodeRunInfoModel(
                    task_id=task_id, node_id=task_id, session_id=session_id
                ),
                TaskTrajectoryEventModel(
                    task_id=task_id,
                    node_id=task_id,
                    action_type="submit",
                    status_to="PENDING",
                ),
            ]
        )
    return task_id, session_id


@pytest.fixture
def completed_todo(world, signed_api, projection_snapshot, e2e_recorder):
    from agentclaw.community.core.repository.implementations.task.todos.models import (
        TodoArtifactModel,
        TodoModel,
        TodoStageInstanceModel,
    )
    from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage import (
        TaskArtifactObjectReadStatus,
        TaskArtifactObjectStoragePlugin,
    )

    call, owner = signed_api

    def prepare(resource_registry, *, product=False):
        run_id = e2e_recorder.case_run_id
        todo_id, version = f"todo-{run_id}", f"version-{run_id}"
        artifact_id = f"artifact-{run_id}"
        path = f"{TODOS}/{todo_id}"
        artifact_path = f"{path}/artifacts/{artifact_id}/content"
        space_id = call(
            "POST",
            SPACES + "/create",
            201,
            body={
                "space_name": todo_id,
                "skipSC": True,
            },
        )["space_id"]

        def remove_space():
            space_path = f"{SPACES}/{space_id}"
            call("DELETE", space_path)
            call("GET", space_path + "/members", 404)

        resource_registry.register("todo space", str(space_id), remove_space)

        def absent():
            call("GET", path, 404)
            call("GET", artifact_path, 404)

        database = projection_snapshot(todo_id, absent)
        context_id = call(
            "POST",
            CONTEXTS,
            body={
                "space": {"space_id": str(space_id), "environment": "dev"},
                "principal_ref": {"principal_type": "human", "principal_id": owner},
                "method_kind": "Open + Group",
                "objective": todo_id,
            },
        )["collab_context_id"]
        product_id = (
            _completed_product(world, database, owner, todo_id) if product else None
        )
        contents = f"Todo output for {run_id}\n".encode()
        storage_id = f"task-artifacts/{artifact_id}.txt"
        digest = hashlib.sha256(contents).hexdigest()
        if not product:
            storage = world.get(TaskArtifactObjectStoragePlugin)

            def remove_bytes():
                assert storage.delete_object(storage_id)
                assert (
                    storage.get_object(storage_id).status
                    is TaskArtifactObjectReadStatus.NOT_FOUND
                )

            resource_registry.register("todo artifact bytes", artifact_id, remove_bytes)
            assert storage.put_object(storage_id, contents)

        with database.transactional_orm_session() as session:
            session.add(
                TodoModel(
                    todo_id=todo_id,
                    space_id=space_id,
                    title=todo_id,
                    description="Fixture",
                    template_id="",
                    template_version_id=version,
                    template_name_snapshot="Fixture",
                    bot_id="",
                    bot_name="",
                    status="completed",
                    collab_context_id=context_id,
                    product_collet_id=product_id,
                    created_by=owner,
                )
            )
            session.add(
                TodoStageInstanceModel(
                    stage_instance_id=f"stage-{run_id}",
                    todo_id=todo_id,
                    template_version_id=version,
                    stage_key="review",
                    stage_order=0,
                    stage_name="Review",
                    purpose="Fixture",
                    stage_kind="human",
                    executor_subject_type="human",
                    executor_subject_id=owner,
                    executor_subject_name=owner,
                    owner_user_id=owner,
                    owner_user_name=owner,
                    completion_gate_json="[]",
                    status="completed",
                    completed_at=datetime.now(timezone.utc),
                )
            )
            if not product:
                session.add(
                    TodoArtifactModel(
                        artifact_id=artifact_id,
                        todo_id=todo_id,
                        collab_context_id=context_id,
                        execution_id="fixture",
                        artifact_name="fixture.txt",
                        artifact_kind="file",
                        content=json.dumps(
                            {
                                "kind": "file",
                                "file_name": "fixture.txt",
                                "file_type": "text/plain",
                                "storage_id": storage_id,
                                "size": len(contents),
                            }
                        ),
                        content_hash=digest,
                        creator=owner,
                    )
                )
        return todo_id, artifact_id, digest

    return prepare


def _completed_product(world, database, owner, title):
    from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
        ActorContext,
    )
    from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
        PrincipalRef,
    )
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRolloutRow,
        ColletRow,
        StageRolloutRow,
    )
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_repository import (
        SqlProductBusinessRepository,
    )
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
        default_composition,
    )

    actor = ActorContext(PrincipalRef("human", owner), "service_api_e2e")
    repository = world.get(SqlProductBusinessRepository)
    stages = """stages:
  - name: review
    candidates: [{type: bot, uuid: fixture-never-dispatched}]
    depends_on: []
    acceptance: {condition: recorded}
"""
    profile = repository.create_profile(title, default_composition(), stages, actor)
    history = repository.create_collet(profile.definition.id, title, actor)
    with database.transactional_orm_session() as session:
        collet = session.get(ColletRow, history.collet.id)
        rollout = session.get(ColletRolloutRow, history.current_rollout_id)
        stage = (
            session.query(StageRolloutRow).filter_by(collet_rollout_id=rollout.id).one()
        )
        collet.status = rollout.status = stage.status = "ACCEPTANCE_SUCCEED"
    return history.collet.id
