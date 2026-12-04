from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-MANIFEST-001",
    suite="backend-manifest",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/config-manifest",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/capabilities",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/last-apply",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
        "POST /openapi/v1/bots/{bot_id}/config-manifest/apply",
    ],
    summary="Preview a stored manifest without changing the last persisted apply",
)
def test_manifest_preview_preserves_history(bot_path, api, sim_api, e2e_recorder):
    base = bot_path + "/config-manifest"
    stored = api("GET", base)
    capabilities = api("GET", base + "/capabilities")
    e2e_recorder.expect(
        "supported schema",
        stored["schema_version"] in capabilities["schema_versions"],
        True,
    )
    last = api("GET", base + "/last-apply")
    e2e_recorder.expect("provisioning apply succeeded", last["result"], "SUCCEEDED")
    history = api("GET", base + "/applies/" + last["apply_id"])
    e2e_recorder.expect(
        "persisted apply identity",
        (history["bot_id"], history["apply_id"]),
        (stored["bot_id"], last["apply_id"]),
    )
    preview = api("POST", base + "/apply", dry_run="true")
    e2e_recorder.expect("preview has no persisted id", preview["apply_id"], "")
    e2e_recorder.expect(
        "unchanged history",
        api("GET", base + "/last-apply")["apply_id"],
        last["apply_id"],
    )


@e2e_case(
    id="BACKEND-MANIFEST-002",
    suite="backend-manifest",
    layer="simulator",
    state="draft",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/config-manifest",
        "GET /openapi/v1/bots/{bot_id}/config-manifest",
        "POST /openapi/v1/bots/{bot_id}/config-manifest/export",
        "DELETE /openapi/v1/bots/{bot_id}/config-manifest",
    ],
    summary="Write a manifest, wait for its own delivery, export and clear it",
)
def test_manifest_delivery(bot_path, api, sim_api, e2e_recorder):
    import yaml

    base = bot_path + "/config-manifest"
    content = "Unique persona " + sim_api.run_id
    document = yaml.safe_dump(
        {
            "schema_version": 1,
            "manifest": {"identity": [{"type": "SOUL.md", "content": content}]},
        }
    )
    stored = api("PUT", base, body={"document": document})
    apply_id = stored["apply"]["apply_id"]
    e2e_recorder.expect("delivery started", stored["apply"]["result"], "RUNNING")

    def delivered():
        result = api("GET", base + "/applies/" + apply_id)["result"]
        return result != "RUNNING", result

    e2e_recorder.expect(
        "delivered",
        sim_api.wait_until(delivered, desc="manifest delivery"),
        "SUCCEEDED",
    )
    e2e_recorder.expect(
        "document readback",
        yaml.safe_load(api("GET", base)["document"]),
        yaml.safe_load(document),
    )
    exported = yaml.safe_load(api("POST", base + "/export", body={})["document"])
    source = exported["sources"]["from_bot"]
    e2e_recorder.expect(
        "exported workspace source",
        (source["bot_id"], source["owner_id"]),
        (bot_path.rsplit("/", 1)[1], sim_api.staff_id),
    )
    api("DELETE", base)
    e2e_recorder.expect("empty document", api("GET", base)["size_bytes"], 0)
