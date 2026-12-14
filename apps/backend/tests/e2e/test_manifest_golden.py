"""Manifest delivery must survive actual drift and repeat application."""

import yaml
from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-MANIFEST-001",
    suite="backend-manifest-golden",
    layer="simulator",
    state="draft",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/config-manifest",
        "GET /openapi/v1/bots/{bot_id}/config-manifest",
        "POST /openapi/v1/bots/{bot_id}/config-manifest/apply",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
    ],
    summary="Read delivered persona bytes, use them in a runtime artifact, repair real drift and replay without duplicating effects",
)
def test_manifest_drift_replay(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    base = bot_path + "/config-manifest"
    identity = bot_path + "/identity/SOUL"
    marker = unique_marker()
    content = "You are a test assistant. Golden receipt code: " + marker
    receipt = "receipt-" + sim_api.run_id + ".txt"
    preserved = "preserved-" + sim_api.run_id + ".txt"
    resources = bot_path + "/resources"

    def delivered(result):
        apply_id = result["apply_id"]
        assert apply_id

        def poll():
            row = api("GET", base + "/applies/" + apply_id)
            return row["result"] != "RUNNING", row

        row = sim_api.wait_until(poll, desc="own manifest apply")
        e2e_recorder.expect("own apply identity", row["apply_id"], apply_id)
        e2e_recorder.expect("apply succeeded", row["result"], "SUCCEEDED")
        return apply_id

    try:
        response = binary_api.post(
            resources + "/upload",
            params={"path": preserved},
            content=b"keep",
            headers={"Content-Type": "application/octet-stream"},
        )
        e2e_recorder.expect("unmanaged file uploaded", response.status_code, 201)
        document = yaml.safe_dump(
            {
                "schema_version": 1,
                "manifest": {
                    "identity": [{"type": "SOUL.md", "content": content}],
                },
            }
        )
        first = delivered(api("PUT", base, body={"document": document})["apply"])
        e2e_recorder.expect(
            "persisted manifest document",
            yaml.safe_load(api("GET", base)["document"]),
            yaml.safe_load(document),
        )
        e2e_recorder.expect(
            "device persona bytes", api("GET", identity)["content"], content
        )
        with message_runtime(sim_api, bot_path, resource_registry, e2e_recorder) as (
            send,
            _,
            _,
            _,
        ):
            send(
                f"Read SOUL.md. Write only its Golden receipt code to workspace file {receipt}, without a newline. Use file tools; do not invent the value."
            )
        e2e_recorder.expect(
            "runtime used delivered identity",
            api("GET", resources + "/preview", path=receipt)["content"],
            marker,
        )
        api("PUT", identity, body={"content": "external drift"})
        e2e_recorder.expect(
            "real drift observed", api("GET", identity)["content"], "external drift"
        )
        repaired = delivered(api("POST", base + "/apply", expected_status=202))
        e2e_recorder.expect("repair owns a new apply", repaired != first, True)
        e2e_recorder.expect("drift repaired", api("GET", identity)["content"], content)
        delivered(api("POST", base + "/apply", expected_status=202))
        e2e_recorder.expect(
            "replay exact persona", api("GET", identity)["content"], content
        )
        e2e_recorder.expect(
            "unmanaged data preserved",
            api("GET", resources + "/preview", path=preserved)["content"],
            "keep",
        )
        e2e_recorder.expect(
            "receipt unchanged after replay",
            api("GET", resources + "/preview", path=receipt)["content"],
            marker,
        )
        # Explicit empty identity content is supported; document DELETE is not device cleanup.
        delivered(
            api(
                "PUT",
                base,
                body={
                    "document": yaml.safe_dump(
                        {
                            "schema_version": 1,
                            "manifest": {
                                "identity": [{"type": "SOUL.md", "content": ""}]
                            },
                        }
                    )
                },
            )["apply"]
        )
        e2e_recorder.expect(
            "explicit empty content delivered", api("GET", identity)["content"], ""
        )
    finally:
        for path in (receipt, preserved):
            response = binary_api.delete(resources, params={"path": path})
            assert response.status_code in (200, 404)
            assert (
                binary_api.get(resources + "/stat", params={"path": path}).status_code
                == 404
            )
