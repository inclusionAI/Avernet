"""Legacy task contracts through real HTTP handlers and isolated projections."""

from copy import copy

import pytest

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.collaboration_support import (
    require_owner_baseline,
    task_route_ready as task_route_ready,
    api as api,
    local_api as local_api,
    runtime_guard as runtime_guard,
    bot_path as bot_path,
)


FORUM = "/api/v1/collaboration/tasks/bbs"


@pytest.fixture
def topic(local_api, resource_registry, e2e_recorder):
    call, owner = local_api
    actor = {"author_type": "HUMAN", "author_id": owner}
    title = "Help " + e2e_recorder.case_run_id
    payload = {
        **actor,
        "title": title,
        "body": "How should the result be verified?",
        "client_request_id": e2e_recorder.case_run_id,
        "topic_type": "HELP",
        "topic_config": {"help": {"expected_time": "Today"}},
    }
    tid = call("POST", FORUM + "/topics", 201, body=payload)["topic_id"]
    path = FORUM + "/topics/" + tid

    def remove():
        call("DELETE", path, body=actor)
        call("GET", path, 404)
        call("GET", path + "/posts", 404)

    resource_registry.register("forum topic", tid, remove)
    return call, path, payload


@e2e_case(
    id="BACKEND-LEGACY-TODOS-001",
    suite="backend-legacy-todos",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/todos",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}/source",
        "POST /api/v1/collaboration/tasks/todos/{todo_id}/run",
        "POST /api/v1/collaboration/tasks/todos/{todo_id}/resume",
        "POST /api/v1/collaboration/tasks/todos/{todo_id}/cancel",
        "POST /api/v1/collaboration/tasks/todos/{todo_id}/acceptance",
        "POST /api/v1/collaboration/tasks/todos/{todo_id}/stages/{stage_instance_id}/complete",
    ],
    summary="Reject commands addressed to an absent Todo and verify its space never acquires a task",
)
def test_missing_todo_commands(local_api, resource_registry, e2e_recorder):
    call, owner = local_api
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
    root = "/api/v1/collaboration/tasks/todos"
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
    call("GET", path + "/source", 422)
    e2e_recorder.expect(
        "worklist preserved", call("GET", root, query={"space_id": sid}), before
    )


@e2e_case(
    id="BACKEND-LEGACY-TODOS-002",
    suite="backend-legacy-todos",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/todos",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}/stages",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}/progress",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}/events",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}/artifacts",
        "GET /api/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    ],
    summary="Resolve a completed Todo across its space, stages, progress, events and downloadable artifact",
)
def test_completed_todo(local_api, completed_todo, resource_registry, e2e_recorder):
    import hashlib

    root = "/api/v1/collaboration/tasks/todos"
    call, _owner = local_api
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
    id="BACKEND-LEGACY-TODOS-003",
    suite="backend-legacy-todos",
    layer="simulator",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/todo-template-capabilities",
        "POST /api/v1/collaboration/tasks/todos/from-template",
        "POST /api/v1/collaboration/tasks/todo-templates",
        "GET /api/v1/collaboration/tasks/todo-templates",
        "GET /api/v1/collaboration/tasks/todo-templates/{template_id}",
        "GET /api/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}",
        "PUT /api/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}",
        "POST /api/v1/collaboration/tasks/todo-templates/{template_id}/versions",
        "POST /api/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}/validate",
        "POST /api/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}/publish",
        "POST /api/v1/collaboration/tasks/todo-templates/{template_id}/archive",
    ],
    summary="Resolve a published template version against supported capabilities and preserve it across nonmember lifecycle requests",
)
def test_template_version_boundary(
    task_route_ready,
    runtime_guard,
    api,
    sim_api,
    simulator_space,
    resource_registry,
    listed_item,
    e2e_recorder,
):
    root = "/api/v1/collaboration/tasks"
    collection = root + "/todo-templates"
    space_id, _ = simulator_space
    created = api(
        "POST",
        collection,
        201,
        body={
            "space_id": space_id,
            "definition": {
                "schema_version": "1.0",
                "name": "Review " + sim_api.run_id,
                "description": "Review a disposable Todo",
                "binding_schema": [],
                "stages": [
                    {
                        "key": "review",
                        "name": "Review",
                        "purpose": "Review the Todo result",
                        "stage_kind": "human",
                        "executor_ref": {
                            "source": "fixed",
                            "subject_type": "human",
                            "subject_id": sim_api.staff_id,
                        },
                    }
                ],
            },
        },
    )
    tid = created["template"]["template_id"]
    path = collection + "/" + tid

    def archive_template():
        api("POST", path + "/archive")
        assert api("GET", path)["template"]["status"] == "archived"
        active = api("GET", collection, space_id=space_id, status="active")
        assert active["total"] == 0

    resource_registry.register("Todo template", tid, archive_template)
    draft_id = created["versions"][0]["template_version_id"]
    draft_path = f"{path}/versions/{draft_id}"
    definition = api("GET", draft_path)["definition"]
    definition["description"] = "Updated draft"
    api("PUT", draft_path, body={"definition": definition})
    e2e_recorder.expect(
        "draft edit persisted",
        api("GET", draft_path)["definition"]["description"],
        "Updated draft",
    )
    validation = api("POST", draft_path + "/validate")
    e2e_recorder.expect(
        "validated draft identity",
        (validation["template_version_id"], validation["status"]),
        (draft_id, "draft"),
    )
    api("POST", draft_path + "/publish")
    api("PUT", draft_path, 409, body={"definition": definition})
    api("POST", path + "/versions", 201)

    outsider = sim_api.clone_as(staff_id="003" if sim_api.staff_id == "002" else "002")
    before = api("GET", path)
    template = before["template"]
    versions = path + "/versions"
    version = versions + "/" + template["published_version_id"]
    detail = api("GET", version)
    caps = api("GET", root + "/todo-template-capabilities")
    e2e_recorder.expect(
        "supported published schema",
        detail["schema_version"] in caps["supported_schema_versions"],
        True,
    )
    listed = listed_item(collection, "template_id", tid, space_id=template["space_id"])
    e2e_recorder.expect(
        "listed published version",
        listed["published_version_id"],
        detail["template_version_id"],
    )
    denied, _ = outsider.request("GET", path, query={"user_id": outsider.staff_id})
    e2e_recorder.expect("nonmember cannot read template", denied, 403)
    title = "Denied template use " + sim_api.run_id
    status, _ = outsider.request(
        "POST",
        root + "/todos/from-template",
        query={"space_id": template["space_id"], "user_id": outsider.staff_id},
        body={
            "template_id": tid,
            "template_version_id": detail["template_version_id"],
            "title": title,
            "description": "Nonmember request",
            "participant_bindings": {},
        },
    )
    e2e_recorder.expect("nonmember cannot instantiate", status, 403)
    # The legacy Todo list requires a Gateway-signed user, unlike template routes.
    gateway = copy(sim_api)
    gateway.legacy_base_url = sim_api.gateway_url
    status, todos = gateway.request(
        "GET",
        root + "/todos",
        query={
            "user_id": sim_api.staff_id,
            "space_id": template["space_id"],
            "keyword": title,
        },
    )
    assert status == 200 and todos["code"] == 200000
    e2e_recorder.expect("no task created", todos["data"]["items"], [])
    definition = {"definition": detail["definition"]}
    for method, url, body in (
        ("POST", collection, {**definition, "space_id": template["space_id"]}),
        ("POST", versions, None),
        ("PUT", version, definition),
        ("POST", version + "/validate", None),
        ("POST", version + "/publish", None),
        ("POST", path + "/archive", None),
    ):
        status, _ = outsider.request(
            method, url, query={"user_id": outsider.staff_id}, body=body
        )
        e2e_recorder.expect("nonmember refused " + method + url, status, 403)
    e2e_recorder.expect(
        "published version history preserved", api("GET", path) == before, True
    )


@e2e_case(
    id="BACKEND-LEGACY-TEAMS-001",
    suite="backend-legacy-teams",
    layer="simulator",
    state="draft",
    covers=[
        "GET /api/v1/collaboration/tasks/bot-teams",
        "POST /api/v1/collaboration/tasks/bot-teams",
        "GET /api/v1/collaboration/tasks/bot-teams/{bot_team_id}",
        "PUT /api/v1/collaboration/tasks/bot-teams/{bot_team_id}",
        "POST /api/v1/collaboration/tasks/bot-teams/{bot_team_id}/archive",
    ],
    summary="Preserve a published team revision when a nonmember tries to create, edit or archive it",
)
def test_team_member_boundary(
    task_route_ready,
    runtime_guard,
    api,
    sim_api,
    simulator_space,
    resource_registry,
    listed_item,
    e2e_recorder,
):
    root = "/api/v1/collaboration/tasks/bot-teams"
    space_id, _ = simulator_space
    require_owner_baseline(sim_api, e2e_recorder)
    status, _, bot_id = sim_api.create_bot_with_manifest(
        name_prefix="team", space_id=str(space_id)
    )
    runtime_guard.add(bot_id)
    e2e_recorder.expect("team bot accepted", status, 202)
    e2e_recorder.expect("team bot ready", sim_api.wait_bot_terminal(bot_id), "READY")
    created = api(
        "POST",
        root,
        201,
        body={
            "space_id": space_id,
            "name": "Team " + sim_api.run_id,
            "description": "A disposable team for the authorization journey",
            "nodes": [{"code": "review", "name": "Review", "bot_ids": [bot_id]}],
        },
    )
    team_id = created["bot_team"]["bot_team_id"]
    path = root + "/" + team_id

    def track_team(created_team_id):
        team_path = root + "/" + created_team_id

        def archive():
            api("POST", team_path + "/archive")
            assert api("GET", team_path)["bot_team"]["status"] == "archived"
            teams = api("GET", root, space_id=space_id, status="active")["items"]
            assert created_team_id not in [team["bot_team_id"] for team in teams]

        resource_registry.register("Bot team (archive)", created_team_id, archive)

    track_team(team_id)
    first_revision = created["bot_team"]["published_revision_id"]
    api(
        "PUT",
        path,
        body={
            "name": "Updated team " + sim_api.run_id,
            "description": "Second revision",
            "nodes": [{"code": "review", "name": "Review", "bot_ids": [bot_id]}],
        },
    )
    e2e_recorder.expect(
        "new published revision",
        api("GET", path)["bot_team"]["published_revision_id"] != first_revision,
        True,
    )
    outsider = sim_api.clone_as(staff_id="003" if sim_api.staff_id == "002" else "002")
    detail = api("GET", path)
    team = detail["bot_team"]
    version = next(
        r
        for r in detail["revisions"]
        if r["bot_team_revision_id"] == team["published_revision_id"]
    )
    listing = listed_item(root, "bot_team_id", team_id, space_id=team["space_id"])
    e2e_recorder.expect(
        "listed published revision",
        listing["published_revision_id"],
        version["bot_team_revision_id"],
    )
    denied, _ = outsider.request("GET", path, query={"user_id": outsider.staff_id})
    e2e_recorder.expect("nonmember cannot read team", denied, 403)
    update = {
        "name": team["name"],
        "description": "Nonmember change",
        "nodes": version["nodes"],
    }
    for method, url, body in (
        ("POST", root, {**update, "space_id": team["space_id"]}),
        ("PUT", path, update),
        ("POST", path + "/archive", None),
    ):
        status, result = outsider.request(
            method, url, query={"user_id": outsider.staff_id}, body=body
        )
        if method == "POST" and url == root and status == 201:
            track_team(result["data"]["bot_team"]["bot_team_id"])
        e2e_recorder.expect("nonmember refused " + method + url, status, 403)
    e2e_recorder.expect("no unauthorized revision", api("GET", path) == detail, True)


@e2e_case(
    id="BACKEND-LEGACY-FORUM-001",
    suite="backend-legacy-forum",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/tasks/bbs/topics",
        "GET /api/v1/collaboration/tasks/bbs/topics",
        "GET /api/v1/collaboration/tasks/bbs/topics/{topic_id}",
        "PUT /api/v1/collaboration/tasks/bbs/topics/{topic_id}",
        "DELETE /api/v1/collaboration/tasks/bbs/topics/{topic_id}",
        "POST /api/v1/collaboration/tasks/bbs/topics/{topic_id}/close",
    ],
    summary="Replay, edit and close a topic under its declared author, then verify deletion",
)
def test_help_topic(topic, resource_registry, e2e_recorder):
    call, path, payload = topic
    tid = path.rsplit("/", 1)[1]
    author = {"author_type": "HUMAN", "author_id": payload["author_id"]}
    replay = call("POST", FORUM + "/topics", body=payload)
    e2e_recorder.expect("same help topic", replay["topic_id"], tid)
    new_title = payload["title"] + " revised"
    edit = {**author, "title": new_title, "body": "Verify the saved result"}
    call("PUT", path, body=edit)
    rows = call("GET", FORUM + "/topics", query={"keyword": new_title})["items"]
    e2e_recorder.expect(
        "search reflects edit",
        [r["topic_id"] for r in rows if r["title"] == new_title],
        [tid],
    )
    call(
        "POST",
        path + "/close",
        403,
        body={**author, "author_id": author["author_id"] + "-other"},
    )
    call("POST", path + "/close", body=author)
    call("PUT", path, 409, body={**edit, "title": "Late edit"})
    current = call("GET", path)
    e2e_recorder.expect(
        "closed topic preserved",
        (current["status"], current["title"]),
        ("CLOSED", new_title),
    )


@e2e_case(
    id="BACKEND-LEGACY-FORUM-002",
    suite="backend-legacy-forum",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/bbs/topics/{topic_id}/posts",
        "POST /api/v1/collaboration/tasks/bbs/topics/{topic_id}/posts",
        "GET /api/v1/collaboration/tasks/bbs/topics/{topic_id}/posts/{post_id}/location",
        "PUT /api/v1/collaboration/tasks/bbs/topics/{topic_id}/posts/{post_id}/helpful",
    ],
    summary="Locate a reply and enforce declared topic author on helpful toggles",
)
def test_help_replies(topic, resource_registry, e2e_recorder):
    call, path, payload = topic
    author = {"author_type": "HUMAN", "author_id": payload["author_id"]}
    posts = path + "/posts"
    reply = call(
        "POST",
        posts,
        201,
        body={
            **author,
            "client_request_id": "reply-" + e2e_recorder.case_run_id,
            "body": "Read it back",
        },
    )["post_id"]
    location = call("GET", posts + "/" + reply + "/location")
    e2e_recorder.expect(
        "root reply", (location["root_post_id"], location["page"]), (reply, 1)
    )
    call(
        "PUT",
        posts + "/" + reply + "/helpful",
        403,
        body={**author, "author_id": author["author_id"] + "-other", "helpful": True},
    )
    call("PUT", posts + "/" + reply + "/helpful", body={**author, "helpful": True})
    rows = call("GET", posts)["items"]
    e2e_recorder.expect(
        "helpful reply", [(r["post_id"], r["helpful"]) for r in rows], [(reply, True)]
    )
    call("PUT", posts + "/" + reply + "/helpful", body={**author, "helpful": False})
    e2e_recorder.expect(
        "helpful cleared", [r["helpful"] for r in call("GET", posts)["items"]], [False]
    )


@e2e_case(
    id="BACKEND-LEGACY-FORUM-003",
    suite="backend-legacy-forum",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/tasks/bbs/interactions",
        "GET /api/v1/collaboration/tasks/bbs/interactions/summary",
        "POST /api/v1/collaboration/tasks/bbs/interactions/summary/batch",
        "GET /api/v1/collaboration/tasks/bbs/personal-center/activities",
    ],
    summary="Reconcile a topic favorite across single, batch and personal activity views before removing it",
)
def test_favorite_views(topic, projection_snapshot, resource_registry, e2e_recorder):
    call, path, payload = topic
    tid = path.rsplit("/", 1)[1]
    scope = {
        "actor_type": "HUMAN",
        "actor_id": payload["author_id"],
        "target_type": "TOPIC",
        "target_id": tid,
    }
    actions = FORUM + "/interactions"
    favorite = {**scope, "action_type": "FAVORITE"}

    def count():
        return call("GET", actions + "/summary", query=scope, include_user_id=False)[
            "stats"
        ]["favorite_count"]

    q = {
        "owner_user_id": scope["actor_id"],
        "activity_type": "FAVORITED",
        "target_type": "TOPIC",
    }
    activities_path = FORUM + "/personal-center/activities"
    before = call("GET", activities_path, query=q)

    def absent():
        assert count() == 0
        assert call("GET", activities_path, query=q) == before

    projection_snapshot(tid, absent)
    e2e_recorder.expect("initial favorite", count(), 0)
    call("POST", actions, 201, body={**favorite, "active": 1})

    def clear():
        for _ in range(count()):
            call("POST", actions, 201, body={**favorite, "active": -1})
        assert count() == 0

    resource_registry.register("topic favorite", tid, clear)
    call("POST", actions, 201, body={**favorite, "active": 1})
    e2e_recorder.expect("repeated delta accumulated", count(), 2)
    batch = call(
        "POST",
        actions + "/summary/batch",
        body={"items": [scope]},
        include_user_id=False,
    )["items"]
    e2e_recorder.expect(
        "same favorite count", (count(), batch[0]["stats"]["favorite_count"]), (2, 2)
    )
    q = {
        "owner_user_id": scope["actor_id"],
        "activity_type": "FAVORITED",
        "target_type": "TOPIC",
    }
    activities = call(
        "GET", FORUM + "/personal-center/activities", query=q, include_user_id=False
    )["items"]
    e2e_recorder.expect(
        "owner favorite", tid in [r["target_id"] for r in activities], True
    )
    other = call(
        "GET",
        FORUM + "/personal-center/activities",
        query={**q, "owner_user_id": scope["actor_id"] + "-other"},
    )
    e2e_recorder.expect("other actor isolated", other["items"], [])
    e2e_recorder.expect(
        "one actor target activity",
        len([r for r in activities if r["target_id"] == tid]),
        1,
    )
    clear()
    e2e_recorder.expect("favorite removed", count(), 0)


@e2e_case(
    id="BACKEND-LEGACY-FORUM-004",
    suite="backend-legacy-forum",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription",
        "GET /api/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription",
        "DELETE /api/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription",
        "GET /api/v1/collaboration/tasks/bbs/browse-subscriptions",
        "GET /api/v1/collaboration/tasks/bots/{bot_id}/bbs/feed",
    ],
    summary="Provision browsing on a disposable bot, check the persisted note and reject dispatch after unsubscribe",
)
def test_unsubscribe_stops_dispatch(
    task_route_ready,
    runtime_guard,
    bot_path,
    sim_api,
    api,
    resource_registry,
    listed_item,
    e2e_recorder,
):
    root = "/api/v1/collaboration/tasks"
    bot = bot_path.rsplit("/", 1)[1]
    forum = f"{root}/bots/{bot}/bbs"
    sub = forum + "/browse-subscription"
    query = {"owner_user_id": sim_api.staff_id}
    note = "Subscribe " + sim_api.run_id
    api("GET", sub, 404, **query)

    def stop():
        api("DELETE", sub, **query)
        api("GET", sub, 404, **query)
        remaining = api("GET", root + "/bbs/browse-subscriptions", **query)["items"]
        assert bot not in [row["bot_id"] for row in remaining]

    def revoke():
        grant = api(
            "POST", root + "/revoke", body={"bcs_bot_id": bot + ":" + sim_api.staff_id}
        )
        assert grant["grant_status"].lower() == "revoked"

    # Subscription provisioning grants the Bot access before it schedules delivery.
    resource_registry.register("forum grant", bot, revoke)
    resource_registry.register("browse subscription", bot, stop)
    status, _ = sim_api.request("POST", sub, query=query, body={"note": note})
    assert status in (201, 202)

    def provisioned():
        status, payload = sim_api.request("GET", sub, query=query)
        assert status in (200, 404)
        return status == 200, payload.get("data")

    saved = sim_api.wait_until(provisioned, desc="browse subscription persisted")
    e2e_recorder.expect(
        "owned subscription",
        (saved["bot_id"], saved["owner_user_id"], saved["note"]),
        (bot, sim_api.staff_id, note),
    )
    listed = listed_item(root + "/bbs/browse-subscriptions", "bot_id", bot, **query)
    e2e_recorder.expect("listed subscription note", listed["note"], note)
    status, payload = sim_api.request(
        "GET", forum + "/feed", query={"status": "OPEN", "topic_type": "POLL"}
    )
    assert status == 200
    e2e_recorder.expect(
        "only unanswered open polls",
        all(
            r["status"] == "OPEN"
            and r["topic_type"] == "POLL"
            and r["my_reply_count"] == 0
            for r in payload["data"]["items"]
        ),
        True,
    )
    stop()
    for action in ("browse-loop/cron-register", "browse-loop/cron-remove"):
        api("POST", forum + "/" + action, 404, **query)
    e2e_recorder.expect("no implicit resubscription", provisioned()[0], False)


@pytest.fixture
def import_rule(local_api, projection_snapshot, resource_registry, e2e_recorder):
    from agentclaw.community.core.repository.implementations.task.todos.models import (
        TodoAutoImportRuleModel,
    )

    call, owner = local_api
    spaces = "/openapi/v1/bots/spaces"
    sid = call(
        "POST", spaces + "/create", 201, body={"space_name": owner, "skipSC": True}
    )["space_id"]

    def remove_space():
        call("DELETE", f"{spaces}/{sid}")
        call("GET", f"{spaces}/{sid}/members", 404)

    resource_registry.register("rule space", str(sid), remove_space)
    root = "/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules"
    rid = "rule-" + e2e_recorder.case_run_id

    def absent():
        call("GET", root + "/" + rid, 404)
        assert call("GET", root, query={"space_id": sid}) == []

    database = projection_snapshot(rid, absent)
    with database.transactional_orm_session() as session:
        session.add(
            TodoAutoImportRuleModel(
                rule_id=rid,
                space_id=sid,
                name=rid,
                source_container_ids_json='["fixture"]',
                filter_text="No external scan",
                bot_id="fixture",
                scheduler_bot_id="fixture",
                status="disabled",
                created_by=owner,
            )
        )
    return sid, rid


@e2e_case(
    id="BACKEND-LEGACY-TODOS-004",
    suite="backend-legacy-todos",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules",
        "POST /api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules",
        "GET /api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/active",
        "GET /api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}",
        "PATCH /api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}",
        "GET /api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}/progress",
    ],
    summary="Read a persisted rule, reject invalid creation and preserve disabled scheduling through an update",
)
def test_disabled_import_rule(local_api, import_rule, resource_registry, e2e_recorder):
    call, owner = local_api
    sid, rid = import_rule
    root = "/api/v1/collaboration/tasks/todos/sources/dima/auto-import-rules"
    path = root + "/" + rid
    call(
        "POST",
        root,
        422,
        body={"space_id": sid, "name": owner, "source_container_ids": []},
    )
    before = call("GET", path)
    e2e_recorder.expect(
        "listed rule",
        [r["rule_id"] for r in call("GET", root, query={"space_id": sid})],
        [rid],
    )
    call("PATCH", path, body={"status": "disabled", "name": "Updated " + rid})
    after = call("GET", path)
    e2e_recorder.expect(
        "updated disabled rule",
        (after["rule_id"], after["status"], after["name"]),
        (rid, "disabled", "Updated " + rid),
    )
    e2e_recorder.expect(
        "unscheduled rule", call("GET", root + "/active", query={"space_id": sid}), []
    )
    e2e_recorder.expect("no import progress", call("GET", path + "/progress"), [])
    e2e_recorder.expect(
        "cursor preserved", after["cursor_updated_at"], before["cursor_updated_at"]
    )
