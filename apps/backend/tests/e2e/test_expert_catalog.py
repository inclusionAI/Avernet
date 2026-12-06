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
