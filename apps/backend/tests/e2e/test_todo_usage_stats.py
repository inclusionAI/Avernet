from avernet_e2e.marker import e2e_case


_SPACES = "/openapi/v1/bots/spaces"
_USAGE_EVENTS = "/openapi/v1/collaboration/tasks/todos/usage-events"
_USAGE_STATS = "/openapi/v1/collaboration/tasks/todos/usage-stats"
_API_USAGE_EVENTS = "/api/v1/collaboration/tasks/todos/usage-events"
_API_USAGE_STATS = "/api/v1/collaboration/tasks/todos/usage-stats"


@e2e_case(
    id="BACKEND-TODO-005",
    suite="backend-todo-usage-stats",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/todos/usage-events",
        "GET /openapi/v1/collaboration/tasks/todos/usage-stats",
        "POST /api/v1/collaboration/tasks/todos/usage-events",
        "GET /api/v1/collaboration/tasks/todos/usage-stats",
    ],
    summary="Record an explicit Todo usage event once and aggregate its PV/UV through both public route families",
)
def test_todo_usage_stats(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    space = call(
        "POST",
        _SPACES + "/create",
        201,
        body={"space_name": owner, "skipSC": True},
    )
    space_id = space["space_id"]

    def remove_space():
        path = f"{_SPACES}/{space_id}"
        call("DELETE", path)
        call("GET", path + "/members", 404)

    resource_registry.register("todo usage stats space", str(space_id), remove_space)

    first = call(
        "POST",
        _USAGE_EVENTS,
        201,
        body={
            "action": "list_view",
            "space_id": space_id,
            "client_event_id": "usage-" + e2e_recorder.case_run_id,
        },
    )
    retry = call(
        "POST",
        _API_USAGE_EVENTS,
        201,
        body={
            "action": "list_view",
            "space_id": space_id,
            "client_event_id": "usage-" + e2e_recorder.case_run_id,
        },
    )
    e2e_recorder.expect(
        "idempotent event across route families",
        (retry["event_id"], retry["event_date"], retry["space_id"]),
        (first["event_id"], first["event_date"], space_id),
    )

    query = {
        "date_from": first["event_date"],
        "date_to": first["event_date"],
        "space_id": space_id,
        "group_by": "date,action,space",
    }
    openapi_stats = call("GET", _USAGE_STATS, query=query)
    api_stats = call("GET", _API_USAGE_STATS, query=query)
    expected_bucket = {
        "date": first["event_date"],
        "action": "list_view",
        "space_id": space_id,
        "todo_id": None,
        "pv": 1,
        "uv": 1,
    }
    e2e_recorder.expect(
        "OpenAPI usage totals and bucket",
        (openapi_stats["totals"], openapi_stats["buckets"]),
        ({"pv": 1, "uv": 1}, [expected_bucket]),
    )
    e2e_recorder.expect(
        "compatibility usage totals and bucket",
        (api_stats["totals"], api_stats["buckets"]),
        ({"pv": 1, "uv": 1}, [expected_bucket]),
    )
