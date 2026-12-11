"""Legacy evaluation DTOs and community-disabled evaluation journeys."""

import os

import pytest

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.publication_support import http_publication as http_publication

from tests.e2e.legacy.test_publication import rejected, validation


E = "/api/service-bot/eval"
FILES = [
    ("sample_files", ("samples.jsonl", b'{"sample":"e2e"}\n', "application/json")),
    ("report_files", ("report.json", b'{"result":"PASS"}', "application/json")),
]


@e2e_case(
    id="BACKEND-LEGACY-EVAL-001", layer="service-api",
    suite="backend-legacy-evaluation", state="ready",
    covers=["GET /api/service-bot/eval/{bot_id}/versions/{bot_version}/detail",
            "GET /api/service-bot/eval/{bot_id}/versions/{bot_version}/history",
            "GET /api/service-bot/eval/submissions/{submission_id}"],
    summary="Evaluation reads require owner and valid pagination, and hide missing Bots",
)
def test_missing_evaluation(legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    base = E + "/missing/versions/1"
    for path in (base + "/detail", base + "/history", E + "/submissions/missing"):
        _, invalid = call("GET", path, 422)
        validation(invalid, "owner_id")
        if "/submissions/" in path:
            validation(invalid, "bot_id")
        _, payload = call("GET", path, query={"owner_id": owner, "bot_id": "missing"})
        rejected(payload, 404)
        e2e_recorder.expect("evaluation data absent", payload["data"], None)
    for field, value in (("page_no", 0), ("page_size", 101)):
        _, invalid = call("GET", base + "/history", 422, query={"owner_id": owner, field: value})
        validation(invalid, field)


@e2e_case(
    id="BACKEND-LEGACY-EVAL-002", layer="service-api",
    suite="backend-legacy-evaluation", state="ready",
    covers=["POST /api/service-bot/eval/{bot_id}/versions/{bot_version}/simple-cert/precheck",
            "POST /api/service-bot/eval/{bot_id}/versions/{bot_version}/simple-cert/sync",
            "POST /api/service-bot/eval/{bot_id}/versions/{bot_version}/simple-cert/submissions"],
    summary="Multipart certification requires both file groups and cannot create a job for an absent Bot",
)
def test_missing_certification(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    base = E + "/missing/versions/1/simple-cert"
    query = {"owner_id": owner}
    for field in ("sample_files", "report_files"):
        _, invalid = call("POST", base + "/submissions", 422, query=query,
                          files=[entry for entry in FILES if entry[0] != field])
        validation(invalid, field)
    for action in ("precheck", "sync", "submissions"):
        _, result = call("POST", base + "/" + action, query=query,
                         files=FILES if action == "submissions" else None)
        rejected(result, 404)
        e2e_recorder.expect("no certification job", result["data"], None)
    _, history = call("GET", E + "/missing/versions/1/history", query=query)
    rejected(history, 404)


@e2e_case(
    id="BACKEND-LEGACY-EVAL-003", layer="simulator",
    suite="backend-legacy-evaluation", state="draft",
    covers=["GET /api/service-bot/eval/{bot_id}/versions/{bot_version}/detail",
            "POST /api/service-bot/eval/{bot_id}/versions/{bot_version}/simple-cert/precheck",
            "POST /api/service-bot/eval/{bot_id}/versions/{bot_version}/simple-cert/sync",
            "POST /api/service-bot/eval/{bot_id}/versions/{bot_version}/simple-cert/submissions",
            "GET /api/service-bot/eval/{bot_id}/versions/{bot_version}/history",
            "GET /api/service-bot/eval/submissions/{submission_id}"],
    summary="Community legacy certification skips jobs, preserves empty history and hides the Bot from outsiders",
)
def test_disabled_certification(http_publication, legacy_binary_api, resource_registry, e2e_recorder):
    j = http_publication
    draft = j.create()
    base = f"{E}/{j.bot_id}/versions/{draft['version']}"
    query = {"owner_id": j.sim.staff_id}
    _, detail = j.legacy("GET", base + "/detail", query=query)
    assert detail["success"] is True
    community_disabled = detail["data"]["cert_state"]["gateway_status"] == "SKIPPED"
    e2e_recorder.expect("fresh certification state", detail["data"]["cert_state"]["gateway_status"],
                        "SKIPPED" if community_disabled else "MISSING")
    for action in ("precheck", "sync"):
        _, result = j.legacy("POST", base + "/simple-cert/" + action, query=query)
        assert result["success"] is True
        expected = ("SKIPPED", True) if community_disabled or action == "precheck" else ("SYNC_FINISHED", False)
        e2e_recorder.expect("certification gate", (result["data"]["gate_status"], result["data"]["allowed"]), expected)
    reference = "missing-" + j.sim.run_id
    _, result = j.legacy("GET", E + "/submissions/" + reference, query={**query, "bot_id": j.bot_id})
    if community_disabled:
        e2e_recorder.expect("poll disabled submission", (result["data"]["submission_id"], result["data"]["task_status"]), (reference, "SKIPPED"))
    else:
        assert result["success"] is False and result["data"] is None
    _, history = j.legacy("GET", base + "/history", query=query)
    e2e_recorder.expect("empty history", (history["data"]["records"], history["data"]["page"]["total"]), ([], 0))
    other = j.sim.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    _, hidden = other.request("GET", base + "/detail", query={**query, "user_id": other.staff_id})
    rejected(hidden, 404)
    response = legacy_binary_api.post(base + "/simple-cert/submissions", params=query, files=FILES,
                                      data={"trigger_source": "manual_simple_cert"})
    assert response.status_code == 200
    payload = response.json()
    if not community_disabled and payload["success"] is False and payload["error_code"] == 500:
        # Live adapter evidence: certification gateway MISSING; precheck SKIPPED;
        # sync SYNC_FINISHED/allowed=false; upstream submission returns HTTP 404.
        # No job is accepted; Bot-scoped history is still empty and LIFO cleans
        # the draft runtime. Keep draft until this provider is available.
        e2e_recorder.expect("unaccepted external submission", payload["data"], None)
        reason = "External certification provider unavailable: multipart submit HTTP 200, success=false, error_code=500; upstream HTTP 404"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    assert payload["success"] is True
    submission = payload["data"]
    e2e_recorder.expect("no external job", (submission["submission_id"], submission["task_status"]), ("", "SKIPPED"))


@e2e_case(
    id="BACKEND-LEGACY-EVAL-004", layer="simulator",
    suite="backend-legacy-evaluation", state="ready",
    covers=["GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/sample-sets",
            "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/tasks",
            "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/tasks/current",
            "GET /api/service-bot/eval/{bot_id}/versions/{bot_version}/history"],
    summary="Missing standard sample set cannot create a task or alter legacy version history",
)
def test_standard_eval_guard(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    draft = j.create()
    base = j.bot + f"/eval/versions/{draft['version']}"
    history_path = f"{E}/{j.bot_id}/versions/{draft['version']}/history"
    query = {"owner_id": j.sim.staff_id}
    _, before = j.legacy("GET", history_path, query=query)
    missing = "missing-" + j.sim.run_id
    sets = j.api("GET", base + "/sample-sets")
    assert missing not in [row["uuid"] for row in sets["sets"]]
    current = j.api("GET", base + "/tasks/current", 404)
    status, result = j.sim.request("POST", base + "/tasks", query={"user_id": j.sim.staff_id}, body={"set_uuid": missing})
    e2e_recorder.expect("missing set conflict", (status, result["code"]), (409, 409000))
    e2e_recorder.expect("task unchanged", j.api("GET", base + "/tasks/current", 404), current)
    _, after = j.legacy("GET", history_path, query=query)
    e2e_recorder.expect("legacy history unchanged", after["data"], before["data"])
    e2e_recorder.expect("no history records", after["data"]["records"], [])
