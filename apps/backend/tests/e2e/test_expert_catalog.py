from urllib.parse import quote

import pytest

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-EXPERT-001",
    layer="simulator",
    suite="backend-expert-catalog",
    state="draft",
    covers=[
        "GET /openapi/v1/experts",
        "GET /openapi/v1/experts/categories",
        "GET /openapi/v1/experts/{expert_id}",
    ],
    summary="Resolve a visible expert by category and verify its catalog metadata against detail",
)
def test_catalog_to_detail(api, sim_api, e2e_recorder):
    catalog = "/openapi/v1/experts"
    page = api("GET", catalog, page_size="1")
    if page["total"] == 0:
        reason = "Simulator tenant requires a published expert for catalog discovery"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    expert = page["items"][0]
    categories = api("GET", catalog + "/categories")
    e2e_recorder.expect("category visible", expert["category"] in categories, True)
    detail = api("GET", catalog + "/" + quote(expert["expert_id"], safe=""))
    for key in ("expert_id", "name", "description", "category", "tags"):
        e2e_recorder.expect(key, detail[key], expert[key])
    empty = api("GET", catalog, keyword="absent-" + sim_api.run_id)
    e2e_recorder.expect("unmatched search", empty, {"total": 0, "items": []})


@e2e_case(
    id="BACKEND-EXPERT-002",
    suite="backend-expert-provisioning",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/experts/{expert_id}/bots",
        "GET /openapi/v1/experts/{expert_id}",
    ],
    summary="Provision a bot from a catalog expert and reconcile the resulting bot identity",
)
def test_create_from_expert(api, sim_api, resource_registry, e2e_recorder):
    import os

    expert = os.environ.get("SIM_TEST_EXPERT_ID")
    if not expert:
        reason = "SIM_TEST_EXPERT_ID must identify a provisionable catalog expert"
        e2e_recorder.mark_blocked(reason)
        raise RuntimeError(reason)
    path = "/openapi/v1/experts/" + quote(expert, safe="")
    e2e_recorder.expect("catalog expert", api("GET", path)["expert_id"], expert)
    name = "expert-" + sim_api.run_id
    created = api(
        "POST",
        path + "/bots",
        202,
        body={
            "bot_name": name,
            "bot_desc": "Expert template check",
            "engine": "openclaw",
            "cluster_name": "ACRA",
            "bot_type": "personal",
        },
    )
    bid = created["bot_id"]
    resource_registry.register(
        "expert bot", bid, lambda: sim_api.delete_bot_and_verify(bid)
    )
    e2e_recorder.expect("provisioned", sim_api.wait_bot_terminal(bid), "READY")
    detail = api("GET", "/openapi/v1/bots/" + bid)
    e2e_recorder.expect(
        "provisioned bot",
        (detail["bot_name"], detail["owner_entity_id"]),
        (name, sim_api.staff_id),
    )
