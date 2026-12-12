import pytest

from avernet_e2e.marker import e2e_case

FORUM = "/openapi/v1/collaboration/tasks/bbs"


@pytest.fixture
def topic(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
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

    resource_registry.register("forum topic", tid, remove)
    return call, path, payload


@e2e_case(
    id="BACKEND-FORUM-001",
    suite="backend-forum-topics",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/bbs/topics",
        "GET /openapi/v1/collaboration/tasks/bbs/topics",
        "GET /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}",
        "PUT /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}",
        "DELETE /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}",
        "POST /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}/close",
        "GET /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}/posts",
        "POST /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}/posts",
        "GET /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}/posts/{post_id}/location",
        "PUT /openapi/v1/collaboration/tasks/bbs/topics/{topic_id}/posts/{post_id}/helpful",
    ],
    summary="Replay a help topic, locate its reply, mark it helpful and protect the closed discussion",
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
    call("PUT", posts + "/" + reply + "/helpful", body={**author, "helpful": True})
    rows = call("GET", posts)["items"]
    e2e_recorder.expect(
        "helpful reply", [(r["post_id"], r["helpful"]) for r in rows], [(reply, True)]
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
    id="BACKEND-FORUM-002",
    suite="backend-forum-interactions",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/bbs/interactions",
        "GET /openapi/v1/collaboration/tasks/bbs/interactions/summary",
        "POST /openapi/v1/collaboration/tasks/bbs/interactions/summary/batch",
        "GET /openapi/v1/collaboration/tasks/bbs/personal-center/activities",
    ],
    summary="Reconcile a topic favorite across single, batch and personal activity views before removing it",
)
def test_favorite_views(topic, resource_registry, e2e_recorder):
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

    e2e_recorder.expect("initial favorite", count(), 0)
    call("POST", actions, 201, body={**favorite, "active": 1})

    def clear():
        if count():
            call("POST", actions, 201, body={**favorite, "active": -1})
        assert count() == 0

    resource_registry.register("topic favorite", tid, clear)
    batch = call(
        "POST",
        actions + "/summary/batch",
        body={"items": [scope]},
        include_user_id=False,
    )["items"]
    e2e_recorder.expect(
        "same favorite count", (count(), batch[0]["stats"]["favorite_count"]), (1, 1)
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
    clear()
    e2e_recorder.expect("favorite removed", count(), 0)
