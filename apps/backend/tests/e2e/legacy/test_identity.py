"""Legacy Identity contracts; device journeys remain draft until Simulator proof."""

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-001",
    suite="backend-legacy-identity",
    layer="service-api",
    state="ready",
    covers=["GET /api/identity/{entity_type}/{entity_id}/{file_type}"],
    summary="Authenticated actor cannot be replaced by a spoof query on any entity type",
)
def test_entity_operator_spoof(legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    for entity_type in ("staff", "proj", "team"):
        path = f"/api/identity/{entity_type}/{owner}/RULES.md"
        status, payload = call("GET", path, 403, query={"user_id": "other-" + owner})
        e2e_recorder.expect("spoof rejected " + entity_type, status, 403)
        e2e_recorder.expect(
            "operator mismatch detail " + entity_type,
            payload["detail"],
            "Operator identity does not match authenticated user",
        )
        e2e_recorder.expect(
            "no file content " + entity_type, "content" in payload, False
        )


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-002",
    suite="backend-legacy-identity",
    layer="service-api",
    state="ready",
    covers=["GET /api/identity/{entity_type}/{entity_id}"],
    summary="List the entity file contract for staff, project and team without unwrapping legacy fields",
)
def test_entity_file_inventory(legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    for entity_type in ("staff", "proj", "team"):
        status, payload = call("GET", f"/api/identity/{entity_type}/{owner}")
        e2e_recorder.expect("inventory status " + entity_type, status, 200)
        e2e_recorder.expect(
            "inventory success " + entity_type, payload["success"], True
        )
        files = payload["files"]
        e2e_recorder.expect(
            "unique filenames", len({f["file_type"] for f in files}), len(files)
        )
        for name in ("SOUL.md", "RULES.md", "CLAUDE.md"):
            e2e_recorder.expect(
                "supported file " + name, name in [f["file_type"] for f in files], True
            )
        e2e_recorder.expect(
            "entity isolation",
            (payload["entity_type"], payload["entity_id"]),
            (entity_type, owner),
        )


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-003",
    suite="backend-legacy-identity",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/identity/{entity_type}/{entity_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/{file_type}",
    ],
    summary="Reject invalid entity and file types before resolving or writing a runtime device",
)
def test_entity_validation(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    for entity_type, file_type, detail in (
        ("invalid", "SOUL.md", "Invalid entity_type"),
        ("staff", "invalid.md", "Invalid file_type"),
    ):
        for method in ("GET", "PUT"):
            status, payload = call(
                method,
                f"/api/identity/{entity_type}/{owner}/{file_type}",
                400,
                body={"content": "must never be written"} if method == "PUT" else None,
            )
            e2e_recorder.expect("validation status", status, 400)
            e2e_recorder.expect(
                "validation detail", payload["detail"].startswith(detail), True
            )
            e2e_recorder.expect("no success payload", "success" in payload, False)


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-004",
    suite="backend-legacy-identity",
    layer="simulator",
    state="ready",
    covers=[
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
    ],
    summary="Cross-read exact persona bytes between legacy and OpenAPI on a disposable bound bot",
)
def test_bot_cross_read(bot_path, api, legacy_api, sim_api, e2e_recorder):
    bot_id = bot_path.rsplit("/", 1)[1]
    old = f"/api/identity/staff/{sim_api.staff_id}/bot/{bot_id}"
    modern = bot_path + "/identity"
    # bot_path registers public Bot deletion and 404 readback in ResourceRegistry.
    for name in ("SOUL", "RULES", "CLAUDE"):
        content = "legacy " + name + " " + sim_api.run_id
        status, payload = legacy_api(
            "PUT", old + "/" + name + ".md", body={"content": content}
        )
        e2e_recorder.expect("legacy write status", status, 200)
        e2e_recorder.expect("legacy write success", payload["success"], True)
        e2e_recorder.expect(
            "new reads legacy", api("GET", modern + "/" + name)["content"], content
        )
        updated = "modern " + content
        api("PUT", modern + "/" + name, body={"content": updated})
        status, payload = legacy_api("GET", old + "/" + name + ".md")
        e2e_recorder.expect("legacy read status", status, 200)
        e2e_recorder.expect("legacy read success", payload["success"], True)
        e2e_recorder.expect("legacy reads new", payload["content"], updated)

    import os

    outsider = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    assert outsider.staff_id != sim_api.staff_id
    for method in ("GET", "PUT"):
        status, payload = outsider.request(
            method,
            old + "/SOUL.md",
            query={"user_id": sim_api.staff_id},
            body={"content": "unauthorized overwrite"} if method == "PUT" else None,
        )
        e2e_recorder.expect("foreign actor rejected", status, 403)
        e2e_recorder.expect("foreign actor error", payload["error_code"], 403)
        e2e_recorder.expect("no persona leak", "content" in payload, False)


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-005",
    suite="backend-legacy-identity",
    layer="simulator",
    state="draft",
    covers=[
        "GET /api/identity/{entity_type}/{entity_id}",
        "GET /api/identity/{entity_type}/{entity_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/{file_type}",
    ],
    summary="Round-trip entity personas on dedicated default-device baselines and restore exact original bytes",
)
def test_entity_device_round_trip(
    legacy_api, baseline, resource_registry, sim_api, e2e_recorder
):
    # These are dedicated, never-delete default-device baselines. The entity
    # API has no DELETE; restore through PUT and verify through GET instead.
    for entity_type in ("staff", "proj", "team"):
        entity_id = baseline("SIM_IDENTITY_" + entity_type.upper() + "_ID")
        root = f"/api/identity/{entity_type}/{entity_id}"
        status, listed = legacy_api("GET", root)
        e2e_recorder.expect("entity inventory status", status, 200)
        e2e_recorder.expect("entity inventory success", listed["success"], True)
        for name in ("SOUL.md", "RULES.md", "CLAUDE.md"):
            path = root + "/" + name
            status, original = legacy_api("GET", path)
            e2e_recorder.expect("baseline readable", status, 200)
            e2e_recorder.expect(
                "baseline content type", isinstance(original["content"], str), True
            )

            def restore(path=path, content=original["content"]):
                status, restored = legacy_api("PUT", path, body={"content": content})
                assert status == 200 and restored["success"] is True
                status, readback = legacy_api("GET", path)
                assert status == 200 and readback["content"] == content

            if not original["content"]:
                reason = "Entity baselines require pre-existing non-empty persona files; no public DELETE can restore absence"
                e2e_recorder.mark_blocked(reason)
                raise RuntimeError(reason)
            resource_registry.register("entity persona restore", path, restore)
            content = "entity " + entity_type + " " + name + " " + sim_api.run_id
            status, written = legacy_api("PUT", path, body={"content": content})
            e2e_recorder.expect("entity write status", status, 200)
            e2e_recorder.expect("entity write success", written["success"], True)
            status, readback = legacy_api("GET", path)
            e2e_recorder.expect("entity read status", status, 200)
            e2e_recorder.expect("entity exact content", readback["content"], content)
            e2e_recorder.expect(
                "entity exact locator",
                (readback["entity_type"], readback["entity_id"]),
                (entity_type, entity_id),
            )


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-006",
    suite="backend-legacy-identity",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
    ],
    summary="Refuse foreign Bot file access even when the query claims the owner identity",
)
def test_foreign_bot_operator(legacy_signed_api, resource_registry, e2e_recorder):
    call, actor = legacy_signed_api
    owner = "foreign-" + actor
    path = f"/api/identity/staff/{owner}/bot/missing-{actor}/SOUL.md"
    for method in ("GET", "PUT"):
        status, payload = call(
            method,
            path,
            403,
            query={"user_id": owner},
            body={"content": "must never be written"} if method == "PUT" else None,
        )
        e2e_recorder.expect("foreign Bot status", status, 403)
        e2e_recorder.expect("foreign Bot success", payload["success"], False)
        e2e_recorder.expect("foreign Bot error code", payload["error_code"], 403)
        e2e_recorder.expect("foreign Bot no content", "content" in payload, False)


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-007",
    suite="backend-legacy-identity",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/identity/{entity_type}/{entity_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/{file_type}",
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
    ],
    summary="An unbound entity or Bot returns a stable 409 conflict without resolver internals",
)
def test_unbound_device_conflict(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    for entity_type in ("staff", "proj", "team"):
        root = f"/api/identity/{entity_type}/{owner}"
        for path in (root + "/SOUL.md", root + f"/bot/missing-{owner}/SOUL.md"):
            for method in ("GET", "PUT"):
                status, payload = call(
                    method,
                    path,
                    409,
                    body={"content": "not written without a device"}
                    if method == "PUT"
                    else None,
                )
                e2e_recorder.expect("unbound conflict status", status, 409)
                e2e_recorder.expect(
                    "unbound stable detail",
                    payload,
                    {"detail": "Bot has no active device"},
                )
