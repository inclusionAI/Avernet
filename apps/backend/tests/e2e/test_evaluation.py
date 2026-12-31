from typing import Annotated

import pytest

from avernet_e2e.marker import e2e_case


@pytest.fixture
def local_evaluation(backend_client, signed_api, e2e_recorder):
    from agentclaw.community.plugin_api.http_client import QUALIFIER_BAAS, HttpClient
    from tests.community.e2e.publish_boundary.local_baas import LocalBaas

    request, _owner = signed_api
    run_id = e2e_recorder.case_run_id

    def create(role):
        bot = request(
            "POST",
            "/openapi/v1/bots",
            201,
            body={
                "bot_name": f"evaluation-{role}-{run_id}",
                "bot_desc": "Community evaluation",
                "engine": "openclaw",
                "bot_type": "service",
                "cluster_name": "ACRA",
            },
        )
        return f"/openapi/v1/bots/{bot['bot_id']}"

    def setup(resource_registry):
        injector = backend_client.app.state.injector
        local_baas = LocalBaas().install(injector)
        transport = injector.get(Annotated[HttpClient, QUALIFIER_BAAS])
        resource_registry.register(
            "local BaaS transport", "evaluation", transport.reset_mock
        )

        # The first Bot of an owner is protected from public deletion. The
        # per-case database is disposed after its BaaS fixture is released.
        create("owner")
        (owner_runtime,) = local_baas.creates()

        def remove_owner_fixture():
            local_baas.delete_bot(owner_runtime)
            assert local_baas.bot_count() == 0

        resource_registry.register(
            "local owner fixture", owner_runtime, remove_owner_fixture
        )
        path = create("target")

        def delete_target():
            request("DELETE", path + "/lifecycle")
            request("GET", path, 404)

        resource_registry.register("service bot", path, delete_target)
        return path, request, run_id

    return setup


@e2e_case(
    id="BACKEND-EVAL-001",
    suite="backend-community-evaluation",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}",
        "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/simple-cert/precheck",
        "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/simple-cert/sync",
        "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/simple-cert/submissions",
        "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/history",
        "GET /openapi/v1/bots/{bot_id}/eval/submissions/{submission_id}",
        "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/standard-eval/results",
    ],
    summary="Community certification precheck and file submission preserve the disabled gate and empty history",
)
def test_community_certification(local_evaluation, resource_registry, e2e_recorder):
    service_bot, api, run_id = local_evaluation(resource_registry)
    cards = api("GET", service_bot + "/lifecycle")["items"]
    e2e_recorder.expect("initial publication available", bool(cards), True)
    version = str(cards[0]["version"])
    base = service_bot + "/eval/versions/" + version
    detail = api("GET", base)
    e2e_recorder.expect(
        "disabled gate version",
        (str(detail["bot_version"]), detail["cert_state"]["gateway_status"]),
        (version, "SKIPPED"),
    )
    for action in ("precheck", "sync"):
        result = api("POST", base + "/simple-cert/" + action)
        e2e_recorder.expect(
            action, (result["gate_status"], result["allowed"]), ("SKIPPED", True)
        )
    result = api(
        "POST",
        base + "/simple-cert/submissions",
        files=[
            (
                "sample_files",
                ("samples.jsonl", b'{"sample":"e2e"}\n', "application/json"),
            ),
            ("report_files", ("report.json", b'{"result":"PASS"}', "application/json")),
        ],
    )
    e2e_recorder.expect(
        "no certification job",
        (result["task_status"], result["submission_id"]),
        ("SKIPPED", ""),
    )
    reference = "submission-" + run_id
    skipped = api("GET", service_bot + "/eval/submissions/" + reference)
    e2e_recorder.expect(
        "disabled submission lookup",
        (skipped["submission_id"], skipped["task_status"]),
        (reference, "SKIPPED"),
    )
    result = api(
        "POST",
        base + "/standard-eval/results",
        body={
            "task_id": 0,
            "task_uuid": reference,
            "task_status": "success",
            "gate_status": "PASSED",
        },
    )
    e2e_recorder.expect(
        "disabled result persistence",
        (result["saved"], result["gate_status"]),
        (False, "SKIPPED"),
    )
    history = api("GET", base + "/history")
    e2e_recorder.expect(
        "no certification records",
        (history["records"], history["page"]["total"]),
        ([], 0),
    )


@e2e_case(
    id="BACKEND-EVAL-002",
    suite="backend-community-evaluation",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/environments",
        "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/environments/current",
        "DELETE /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/environments/current",
    ],
    summary="Community evaluation reports unsupported provisioning consistently through teardown",
)
def test_community_eval_environment(local_evaluation, resource_registry, e2e_recorder):
    service_bot, api, _run_id = local_evaluation(resource_registry)
    cards = api("GET", service_bot + "/lifecycle")["items"]
    e2e_recorder.expect("version available", bool(cards), True)
    path = service_bot + f"/eval/versions/{cards[0]['version']}/environments"
    api("POST", path, 422, body={"env_name": "eval-main"})
    api("POST", path, 422, body={"instance_count": 9})
    created = api("POST", path, body={"default_tag": "eval", "ttl_minutes": 1})
    current = api("GET", path + "/current")
    e2e_recorder.expect(
        "requested environment unavailable", created["build_status"], "not_supported"
    )
    e2e_recorder.expect(
        "current environment",
        (current["supported"], current["build_status"]),
        (False, "not_supported"),
    )
    removed = api(
        "DELETE", path + "/current", query={"reason": "standard_eval_finished"}
    )
    e2e_recorder.expect(
        "teardown has no target",
        (removed["destroyed"], removed["destroy_status"]),
        (False, "skipped"),
    )


@e2e_case(
    id="BACKEND-EVAL-003",
    suite="backend-community-evaluation",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/sample-sets",
        "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/tasks/current",
        "POST /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/tasks",
    ],
    summary="A nonexistent sample set cannot create or replace an evaluation task",
)
def test_unavailable_sample_set(service_bot, api, sim_api, e2e_recorder):
    cards = api("GET", service_bot + "/lifecycle")["items"]
    e2e_recorder.expect("draft available", bool(cards), True)
    base = service_bot + f"/eval/versions/{cards[0]['version']}"
    missing = "missing-" + sim_api.run_id
    sets = api("GET", base + "/sample-sets")
    e2e_recorder.expect(
        "absent sample set", missing in [s["uuid"] for s in sets["sets"]], False
    )
    before = api("GET", base + "/tasks/current", 404)
    api("POST", base + "/tasks", 409, body={"set_uuid": missing})
    e2e_recorder.expect(
        "current task preserved", api("GET", base + "/tasks/current", 404), before
    )


@e2e_case(
    id="BACKEND-EVAL-005",
    suite="backend-evaluation-discovery",
    layer="simulator",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/space",
        "GET /openapi/v1/bots/all",
        "GET /openapi/v1/bots/spaces/{space_id}/members",
        "GET /openapi/v1/bots/{bot_id}/eval/versions/{bot_version}",
    ],
    summary="Reconcile one service Bot, its Space membership and its draft version from the inventory card",
)
def test_inventory_evaluation_version(
    simulator_space, service_bot, api, binary_api, sim_api, e2e_recorder
):
    space_id, space_path = simulator_space
    bot_id = service_bot.rsplit("/", 1)[1]
    assigned = api("PUT", service_bot + "/space", body={"space_id": str(space_id)})
    e2e_recorder.expect(
        "Bot assigned to the test Space",
        (assigned["bot_id"], str(assigned["space_id"]), assigned["changed"]),
        (bot_id, str(space_id), True),
    )
    name = "publish-" + sim_api.run_id
    root = "/openapi/v1/bots"

    def bot_card():
        response = binary_api.get(
            root + "/all",
            params={"keyword": name, "user_id": sim_api.staff_id},
            headers={"X-Space-Id": str(space_id)},
        )
        e2e_recorder.expect("Space inventory available", response.status_code, 200)
        cards = response.json()["data"]["items"]
        matches = [item for item in cards if item["bot_id"] == bot_id]
        e2e_recorder.expect("exact Bot inventory match", len(matches), 1)
        return matches[0]

    card = bot_card()
    e2e_recorder.expect(
        "inventory Bot identity and Space",
        (card["bot_name"], card["bot_type"], card["space"]["space_id"]),
        (name, "service", str(space_id)),
    )
    roster = api("GET", space_path + "/members")["items"]
    e2e_recorder.expect(
        "same Space owner",
        [member["is_creator"] for member in roster if member["user_id"] == sim_api.staff_id],
        [True],
    )
    version = card["publication_version"]
    assert isinstance(version, int)
    path = service_bot + f"/eval/versions/{version}"
    evaluated = api("GET", path)
    e2e_recorder.expect("inventory version resolves", str(evaluated["bot_version"]), str(version))
    reread = bot_card()
    e2e_recorder.expect(
        "evaluation read preserves the inventory version",
        (reread["card_id"], reread["publication_version"]),
        (card["card_id"], version),
    )
    e2e_recorder.expect("evaluation readback", api("GET", path)["bot_version"], evaluated["bot_version"])
