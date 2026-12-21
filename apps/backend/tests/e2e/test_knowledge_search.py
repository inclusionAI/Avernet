"""Code-First coverage for the read-only knowledge search route."""

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-KNOWLEDGE-SEARCH-001",
    suite="backend-knowledge-search",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/search",
    ],
    summary="Fail closed when knowledge integration is unavailable before any provider request",
)
def test_knowledge_search_fails_closed_when_integration_is_unavailable(
    backend_client, e2e_recorder, resource_registry
):
    response = backend_client.post(
        "/api/knowledge/spaces/1/knowledge-bases/e2e-missing/search",
        json={"query": "question"},
    )
    e2e_recorder.expect(
        "search requires authentication",
        (response.status_code, response.json().get("detail")),
        (503, {"code": "KNOWLEDGE_INTEGRATION_UNAVAILABLE"}),
    )
