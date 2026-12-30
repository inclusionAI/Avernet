import pytest

from avernet_e2e.marker import e2e_case

_TASKS = "/openapi/v1/collaboration/tasks"
_TODOS = _TASKS + "/todos"
_CONTEXTS = "/openapi/v1/collaboration/task/context_collab"
_SPACES = "/openapi/v1/bots/spaces"


@e2e_case(
    id="BACKEND-TODO-001",
    suite="backend-todo-execution-history",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/stages",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/progress",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/events",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    ],
    summary="Resolve a completed Todo across its space, stages, progress, events and downloadable artifact",
)
def test_completed_todo(signed_api, completed_todo, resource_registry, e2e_recorder):
    import hashlib

    root = "/openapi/v1/collaboration/tasks/todos"
    call, _owner = signed_api
    tid, aid, digest = completed_todo(resource_registry)
    path = root + "/" + tid
    todo = call("GET", path)
    e2e_recorder.expect(
        "completed Todo",
        (todo["todo_id"], todo["status"], bool(todo["completed_at"])),
        (tid, "completed", True),
    )
    page = call(
        "GET", root, query={"space_id": todo["space_id"], "keyword": todo["title"]}
    )
    (listed,) = [row for row in page["items"] if row["todo_id"] == tid]
    e2e_recorder.expect("space status", listed["status"], todo["status"])
    stages = call("GET", path + "/stages")
    e2e_recorder.expect(
        "stages for the same version",
        bool(stages)
        and all(
            r["todo_id"] == tid
            and r["template_version_id"] == todo["template_version_id"]
            for r in stages
        ),
        True,
    )
    progress = call("GET", path + "/progress")
    e2e_recorder.expect(
        "execution projection",
        (progress["todo_id"], progress["status"]),
        (tid, todo["status"]),
    )
    events = call("GET", path + "/events")
    seq = [r["event_seq"] for r in events]
    e2e_recorder.expect(
        "ordered unique events", bool(seq) and seq == sorted(set(seq)), True
    )
    artifacts = path + "/artifacts"
    record = next(r for r in call("GET", artifacts) if r["artifact_id"] == aid)
    e2e_recorder.expect("owned output", record["todo_id"], tid)
    response = call(
        "GET",
        artifacts + "/" + aid + "/content",
        query={"disposition": "attachment"},
        raw=True,
    )
    e2e_recorder.expect(
        "artifact bytes and disposition",
        (
            hashlib.sha256(response.content).hexdigest(),
            response.headers["content-disposition"].startswith("attachment"),
        ),
        (digest, True),
    )


@e2e_case(
    id="BACKEND-TODO-002",
    suite="backend-todo-command-admission",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/run",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/resume",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/cancel",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/acceptance",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/stages/{stage_instance_id}/complete",
    ],
    summary="Reject commands addressed to an absent Todo and verify its space never acquires a task",
)
def test_missing_todo_commands(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    spaces = "/openapi/v1/bots/spaces"
    space = call(
        "POST", spaces + "/create", 201, body={"space_name": owner, "skipSC": True}
    )
    sid = space["space_id"]

    def remove():
        path = f"{spaces}/{sid}"
        call("DELETE", path)
        call("GET", path + "/members", 404)

    resource_registry.register("todo space", str(sid), remove)
    root = "/openapi/v1/collaboration/tasks/todos"
    path = root + "/absent-" + e2e_recorder.case_run_id
    before = call("GET", root, query={"space_id": sid})
    e2e_recorder.expect("new space worklist", before, {"total": 0, "items": []})
    for command, body in (
        ("run", None),
        ("resume", None),
        ("cancel", {"reason": "No task"}),
        ("acceptance", {"decision_id": owner, "verdict": "approved"}),
        ("stages/missing/complete", {"summary": "No stage", "idempotency_key": owner}),
    ):
        call("POST", path + "/" + command, 404, body=body)
    call("GET", path, 404)
    e2e_recorder.expect(
        "worklist preserved", call("GET", root, query={"space_id": sid}), before
    )


@e2e_case(
    id="BACKEND-TODO-003",
    suite="backend-todo-product-interactions",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions/{interaction_id}/cancel",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    ],
    summary="Keep interaction history and blocking state unchanged when a completed product Todo receives a late message",
)
def test_terminal_interaction_guard(
    signed_api, completed_todo, resource_registry, e2e_recorder
):
    call, _owner = signed_api
    tid, _artifact_id, _digest = completed_todo(resource_registry, product=True)
    path = "/openapi/v1/collaboration/tasks/todos/" + tid
    todo = call("GET", path)
    e2e_recorder.expect(
        "completed baseline",
        (todo["status"], bool(todo["completed_at"])),
        ("completed", True),
    )
    product = path + "/product-interactions"
    before = call("GET", product)
    e2e_recorder.expect(
        "Product Runtime history available", before["timeline"].get("error_code"), None
    )
    legacy = path + "/interactions"
    messages = call("GET", legacy)
    legacy_conflict = call(
        "POST", legacy, 409, body={"message": "Late review"}, raw=True
    )
    e2e_recorder.expect(
        "legacy terminal conflict",
        legacy_conflict.json()["message"],
        "Todo state conflict",
    )
    product_conflict = call(
        "POST",
        product,
        409,
        body={
            "client_request_id": e2e_recorder.case_run_id,
            "message": "Late revision",
        },
        raw=True,
    )
    e2e_recorder.expect(
        "product terminal conflict",
        product_conflict.json()["message"],
        "Todo is terminal",
    )
    missing = path.rsplit("/", 1)[0] + "/absent-" + e2e_recorder.case_run_id
    call("POST", missing + "/product-interactions/missing/cancel", 404)
    call("POST", missing + "/product-state/sync", 404)
    after = call("GET", product)
    e2e_recorder.expect(
        "Product Runtime history still available",
        after["timeline"].get("error_code"),
        None,
    )
    e2e_recorder.expect(
        "no additional interaction",
        [r["interaction_id"] for r in after["items"]],
        [r["interaction_id"] for r in before["items"]],
    )
    e2e_recorder.expect(
        "blocking interaction preserved",
        (after["can_send"], after["blocking_interaction_id"]),
        (before["can_send"], before["blocking_interaction_id"]),
    )
    e2e_recorder.expect(
        "legacy history preserved",
        [r["event_id"] for r in call("GET", legacy)],
        [r["event_id"] for r in messages],
    )


def _live_product(world, database, owner, title):
    """Persist a Product profile/collet/rollout chain left RUNNING."""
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
        collet.status = rollout.status = stage.status = "RUNNING"
    return history.collet.id


@pytest.fixture
def running_product_todo(world, signed_api, projection_snapshot, e2e_recorder):
    """A live Product Todo carrying one in-flight blocking Human interaction.

    The seeded delivery stays in ``sending`` because only its cancel path
    starts a delivery, so the case can exercise the whole todo cancel →
    SHUTDOWN journey without racing an unrelated human delivery.
    """
    from agentclaw.community.core.repository.implementations.task.todos.models import (
        TodoProductInteractionModel,
        TodoModel,
    )
    from agentclaw.community.core.task.todos.product_interaction_models import (
        TodoProductInteractionKind,
        build_stop_request_id,
    )
    from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
    from agentclaw.community.utils.env_utils import get_current_env

    call, owner = signed_api

    def prepare(resource_registry):
        run_id = e2e_recorder.case_run_id
        todo_id = f"todo-{run_id}"
        blocking_id = f"interaction-{run_id}"
        stop_id = build_stop_request_id(blocking_id)
        path = f"{_TODOS}/{todo_id}"
        space_id = call(
            "POST",
            _SPACES + "/create",
            201,
            body={"space_name": todo_id, "skipSC": True},
        )["space_id"]

        def remove_space():
            space_path = f"{_SPACES}/{space_id}"
            call("DELETE", space_path)
            call("GET", space_path + "/members", 404)

        resource_registry.register("todo space", str(space_id), remove_space)

        def absent():
            call("GET", path, 404)

        database = projection_snapshot(todo_id, absent)
        context_id = call(
            "POST",
            _CONTEXTS,
            body={
                "space": {"space_id": str(space_id), "environment": "dev"},
                "principal_ref": {"principal_type": "human", "principal_id": owner},
                "method_kind": "Open + Group",
                "objective": todo_id,
            },
        )["collab_context_id"]
        product_id = _live_product(world, database, owner, todo_id)
        with database.transactional_orm_session() as session:
            session.add(
                TodoModel(
                    todo_id=todo_id,
                    space_id=space_id,
                    title=todo_id,
                    description="Fixture",
                    template_id="",
                    template_version_id="",
                    template_name_snapshot="Fixture",
                    bot_id="",
                    bot_name="",
                    status="in_progress",
                    collab_context_id=context_id,
                    product_collet_id=product_id,
                    created_by=owner,
                )
            )
            session.add(
                TodoProductInteractionModel(
                    interaction_id=blocking_id,
                    client_request_id=blocking_id,
                    todo_id=todo_id,
                    interaction_kind=TodoProductInteractionKind.HUMAN_MESSAGE.value,
                    target_interaction_id=None,
                    product_collet_id=product_id,
                    actor_id=owner,
                    actor_name=owner,
                    request_message=f"用户对运行中的待办提出修改意见 {run_id}",
                    delivery_state="sending",
                    env=get_current_env(),
                    avernet_tenant=get_current_avernet_tenant(),
                )
            )
        assert stop_id.endswith(":shutdown:v1")
        return todo_id, product_id, blocking_id, stop_id

    return prepare


@e2e_case(
    id="BACKEND-TODO-004",
    suite="backend-todo-product-interactions",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions/{interaction_id}/cancel",
    ],
    summary="Cancel an in-flight interaction so the Todo stops with the explicit-stop consent instead of a replanning retry loop",
)
def test_cancel_inflight_interaction_stops_todo(
    signed_api, running_product_todo, resource_registry, e2e_recorder
):
    import time

    from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
        EXPLICIT_STOP_COMMAND,
    )

    call, _owner = signed_api
    tid, _collet_id, blocking_id, stop_id = running_product_todo(resource_registry)
    path = "/openapi/v1/collaboration/tasks/todos/" + tid
    products = path + "/product-interactions"
    todo = call("GET", path)
    e2e_recorder.expect("live Product Todo", todo["status"], "in_progress")
    before = call("GET", products)
    e2e_recorder.expect(
        "human interaction blocks the Todo",
        (before["can_send"], before["blocking_interaction_id"]),
        (False, blocking_id),
    )
    stop = call("POST", f"{products}/{blocking_id}/cancel")
    e2e_recorder.expect(
        "deterministic stop identity for the cancelled interaction",
        stop["interaction_id"],
        stop_id,
    )
    e2e_recorder.expect(
        "recorded stop request carries the explicit-stop consent text",
        (stop["kind"], stop["request_message"], stop["target_interaction_id"]),
        ("stop_request", EXPLICIT_STOP_COMMAND, blocking_id),
    )
    deadline = time.monotonic() + 60
    while True:
        page = call("GET", products)
        rows = {row["interaction_id"]: row for row in page["items"]}
        settled = (
            (rows.get(stop_id) or {}).get("delivery_state") == "succeeded"
            and (rows.get(blocking_id) or {}).get("delivery_state") == "cancelled"
            and call("GET", path)["status"] == "cancelled"
        )
        if settled or time.monotonic() > deadline:
            break
        time.sleep(0.5)
    stop_row = rows[stop_id]
    e2e_recorder.expect(
        "Product runtime consented to the generated stop command",
        (
            stop_row["delivery_state"],
            (stop_row["response"] or {}).get("type"),
        ),
        ("succeeded", "SHUTDOWN"),
    )
    e2e_recorder.expect(
        "cancelled interaction closed without a retry storm",
        rows[blocking_id]["delivery_state"],
        "cancelled",
    )
    after = call("GET", products)
    e2e_recorder.expect(
        "Todo unblocked by the completed stop",
        (after["can_send"], after["blocking_interaction_id"]),
        (True, None),
    )
    e2e_recorder.expect("Todo cancelled end to end", call("GET", path)["status"], "cancelled")


@e2e_case(
    id="BACKEND-TODO-005",
    suite="backend-todo-usage-events",
    layer="service-api",
    state="draft",
    covers=[
        "POST /api/v1/collaboration/tasks/todos/user-action-events",
        "POST /openapi/v1/collaboration/tasks/todos/user-action-events",
    ],
    summary="Record one Todo user-action metrics event idempotently",
)
def test_todo_user_action_event_idempotency(
    signed_api, resource_registry, e2e_recorder
):
    call, owner = signed_api
    spaces = "/openapi/v1/bots/spaces"
    space = call(
        "POST", spaces + "/create", 201, body={"space_name": owner, "skipSC": True}
    )
    sid = space["space_id"]

    def remove():
        path = f"{spaces}/{sid}"
        call("DELETE", path)
        call("GET", path + "/members", 404)

    resource_registry.register("todo usage-event space", str(sid), remove)
    body = {
        "event_id": "todo-user-action-" + e2e_recorder.case_run_id,
        "event_name": "todo_list_view",
        "space_id": sid,
    }
    openapi_path = "/openapi/v1/collaboration/tasks/todos/user-action-events"
    internal_path = "/api/v1/collaboration/tasks/todos/user-action-events"
    first = call("POST", internal_path, body=body)
    second = call("POST", openapi_path, body=body)

    e2e_recorder.expect(
        "created event",
        (first["event_id"], first["event_name"], first["created"]),
        (body["event_id"], "todo_list_view", True),
    )
    e2e_recorder.expect(
        "retry is idempotent",
        (second["event_id"], second["event_name"], second["created"]),
        (body["event_id"], "todo_list_view", False),
    )


@e2e_case(
    id="BACKEND-TODO-006",
    suite="backend-todo-followers",
    layer="service-api",
    state="draft",
    covers=[
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/follow",
        "DELETE /openapi/v1/collaboration/tasks/todos/{todo_id}/follow",
        "POST /api/v1/collaboration/tasks/todos/{todo_id}/follow",
        "DELETE /api/v1/collaboration/tasks/todos/{todo_id}/follow",
    ],
    summary="Follow and unfollow a Todo through both API spellings while the owner stays related",
)
def test_todo_follow_relation(
    signed_api, resource_registry, e2e_recorder
):
    call, owner = signed_api
    spaces = "/openapi/v1/bots/spaces"
    root = "/openapi/v1/collaboration/tasks/todos"
    internal = "/api/v1/collaboration/tasks/todos"
    follower = "follower-" + e2e_recorder.case_run_id
    outsider = "outsider-" + e2e_recorder.case_run_id

    sid = call(
        "POST", spaces + "/create", 201, body={"space_name": owner, "skipSC": True}
    )["space_id"]

    def remove():
        path = f"{spaces}/{sid}"
        call("DELETE", path)
        call("GET", path + "/members", 404)

    resource_registry.register("todo follower space", str(sid), remove)
    call(
        "POST",
        f"{spaces}/{sid}/members",
        201,
        body={"member_user_id": follower},
    )
    todo = call(
        "POST",
        root,
        201,
        body={
            "space_id": sid,
            "title": "follower-" + e2e_recorder.case_run_id,
            "description": "Follower relation fixture",
            "mode": "platform_auto",
            "owner": {"user_id": owner, "user_name": owner},
        },
    )
    tid = todo["todo_id"]
    path = root + "/" + tid

    def related(user):
        return call(
            "GET", root, query={"space_id": sid, "related_user_id": user}
        )["items"]

    followed = call("POST", path + "/follow", actor=follower)
    e2e_recorder.expect(
        "follower relation is caller-relative",
        (
            followed["user_id"],
            followed["is_following"],
            followed["is_owner"],
            followed["is_related"],
            followed["follower_count"],
        ),
        (follower, True, False, True, 1),
    )
    e2e_recorder.expect(
        "detail exposes the follow state",
        call("GET", path, actor=follower)["follower_state"]["is_following"],
        True,
    )
    follower_rows = related(follower)
    e2e_recorder.expect(
        "related filter includes the active follower exactly once",
        ([row["todo_id"] for row in follower_rows].count(tid), len(follower_rows)),
        (1, 1),
    )
    e2e_recorder.expect(
        "owner filter still means owner only",
        [row["todo_id"] for row in call(
            "GET", root, query={"space_id": sid, "owner_user_id": follower}
        )["items"]],
        [],
    )
    unfollowed = call("DELETE", path + "/follow", actor=follower)
    e2e_recorder.expect(
        "unfollow clears the active relation",
        (unfollowed["is_following"], unfollowed["is_related"]),
        (False, False),
    )
    e2e_recorder.expect(
        "unfollowed user leaves the related projection",
        [row["todo_id"] for row in related(follower)],
        [],
    )

    owner_followed = call("POST", internal + "/" + tid + "/follow")
    e2e_recorder.expect(
        "owner can follow own Todo",
        (owner_followed["is_following"], owner_followed["is_owner"]),
        (True, True),
    )
    e2e_recorder.expect(
        "owner appears once when owner and follower overlap",
        [row["todo_id"] for row in related(owner)].count(tid),
        1,
    )
    owner_unfollowed = call("DELETE", internal + "/" + tid + "/follow")
    e2e_recorder.expect(
        "owner unfollow keeps owner identity",
        (owner_unfollowed["is_following"], owner_unfollowed["is_owner"]),
        (False, True),
    )
    e2e_recorder.expect(
        "owner remains related after unfollowing",
        [row["todo_id"] for row in related(owner)].count(tid),
        1,
    )
    call(
        "POST",
        internal + "/" + tid + "/follow",
        403,
        actor=outsider,
    )
    e2e_recorder.expect(
        "non-member follow does not create a relation",
        call("GET", path)["follower_state"]["follower_count"],
        0,
    )
