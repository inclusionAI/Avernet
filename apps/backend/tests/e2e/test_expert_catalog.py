from urllib.parse import quote

import pytest

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-EXPERT-001",
    layer="simulator",
    suite="backend-expert-catalog",
    state="ready",
    covers=[
        "GET /openapi/v1/experts",
        "GET /openapi/v1/experts/categories",
        "GET /openapi/v1/experts/{expert_id}",
    ],
    summary="Resolve a visible expert by category and verify its catalog metadata against detail",
)
def test_catalog_to_detail(governed_catalog, api, sim_api, e2e_recorder):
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
    layer="simulator",
    suite="backend-expert-catalog",
    state="ready",
    covers=[
        "POST /openapi/v1/experts/{expert_id}/config-manifest/export",
        "GET /openapi/v1/experts/{expert_id}",
    ],
    summary="Export an expert's manifest and verify it is self-contained, repeatable and matches the declared identity",
)
def test_export_is_self_contained(governed_catalog, api, sim_api, e2e_recorder):
    """The export is the document a swarm agent is provisioned from.

    Three properties matter and none is visible from the route alone: the
    document must declare no source (the grammar has none that addresses an
    expert, so a reference would be unfetchable), every declared identity file
    must survive as its own entry, and exporting twice must agree — the roster
    previews with the same call the submit makes.
    """
    import yaml

    catalog = "/openapi/v1/experts"
    page = api("GET", catalog, page_size="1")
    if page["total"] == 0:
        reason = "Simulator tenant requires a published expert for export"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    expert_id = page["items"][0]["expert_id"]
    path = catalog + "/" + quote(expert_id, safe="") + "/config-manifest/export"

    first = api("POST", path)
    document = yaml.safe_load(first["document"])
    declared = api("GET", catalog + "/" + quote(expert_id, safe=""))

    e2e_recorder.expect("export names its expert", first["expert_id"], expert_id)
    e2e_recorder.expect("document declares no source", "sources" in document, False)
    # Every declared file keeps its own entry, in the author's order.
    e2e_recorder.expect(
        "declared identity files keep their names",
        [entry["type"] for entry in document["manifest"]["identity"]],
        [entry["type"] for entry in declared["identity"]],
    )
    # An expert with identity has a persona; the warnings always say the
    # document depends on nothing external.
    e2e_recorder.expect(
        "warnings state self-containment",
        any("no source" in w for w in first["warnings"]),
        True,
    )

    second = api("POST", path)
    e2e_recorder.expect("export repeatable", second["document"], first["document"])

    # An unknown expert answers 404 from the same route, so a caller cannot use
    # it to probe the id space.
    absent = catalog + "/absent-" + sim_api.run_id + "/config-manifest/export"
    status, _body = sim_api.request("POST", absent)
    e2e_recorder.expect("unknown expert is 404", status, 404)
