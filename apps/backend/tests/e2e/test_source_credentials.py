from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-SOURCE-001",
    suite="backend-source-credentials",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/source-credentials",
        "GET /openapi/v1/bots/source-credentials/{name}",
        "PUT /openapi/v1/bots/source-credentials/{name}",
        "DELETE /openapi/v1/bots/source-credentials/{name}",
    ],
    summary="Rotate a scoped credential as its owning application and verify another application cannot replace it",
)
def test_rotation_ownership(signed_api, resource_registry, e2e_recorder):
    import secrets

    call, _ = signed_api
    root = "/openapi/v1/bots/source-credentials"
    name = "src-" + secrets.token_hex(6)
    path = root + "/" + name
    owner = 7210
    payload = {
        "header_name": "X-Source-Token",
        "secret": secrets.token_urlsafe(24),
        "allowed_prefixes": ["https://example.test/source/"],
    }
    call("PUT", path, application=owner, body=payload)

    def remove():
        call("DELETE", path, application=owner)
        call("GET", path, 404, application=owner)

    resource_registry.register("source credential", name, remove)
    updated = {
        **payload,
        "secret": secrets.token_urlsafe(24),
        "allowed_prefixes": ["https://example.test/revised/"],
    }
    call("PUT", path, 403, application=owner + 1, body=updated)
    e2e_recorder.expect(
        "owner scope preserved",
        call("GET", path, application=owner)["allowed_prefixes"],
        payload["allowed_prefixes"],
    )
    call("PUT", path, application=owner, body=updated)
    detail = call("GET", path, application=owner)
    e2e_recorder.expect(
        "new scope and stable owner",
        (detail["allowed_prefixes"], detail["owner_app_id"]),
        (updated["allowed_prefixes"], owner),
    )
    rows = [r for r in call("GET", root, application=owner) if r["name"] == name]
    e2e_recorder.expect(
        "one masked credential", [r["has_secret"] for r in rows], [True]
    )
    e2e_recorder.expect(
        "no readable secret", any("secret" in row for row in [detail, *rows]), False
    )
