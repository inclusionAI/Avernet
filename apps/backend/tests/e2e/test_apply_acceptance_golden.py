"""R4C2: verify config-manifest and genome apply acceptance on the live device, then converge back."""

import yaml
from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-APPLY-ACCEPTANCE-001",
    suite="backend-apply-acceptance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/config-manifest",
        "PUT /openapi/v1/bots/{bot_id}/config-manifest",
        "DELETE /openapi/v1/bots/{bot_id}/config-manifest",
        "POST /openapi/v1/bots/{bot_id}/config-manifest/apply",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/last-apply",
        "GET /openapi/v1/bots/{bot_id}/identity",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "GET /openapi/v1/bots/{bot_id}/resources/download",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/startup-script",
        "DELETE /openapi/v1/bots/{bot_id}/startup-script",
    ],
    summary="Preview, persist and apply a multi-category manifest, verify byte-exact device and script projections plus 422 refusal, then converge back on revert",
)
def test_manifest_apply_acceptance_and_revert_convergence(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    manifest = bot_path + "/config-manifest"
    soul = bot_path + "/identity/SOUL"
    rules = bot_path + "/identity/RULES"
    resources = bot_path + "/resources"
    startup_script = bot_path + "/startup-script"

    original_soul = api("GET", soul)["content"]
    original_rules = api("GET", rules)["content"]
    original_script = api("GET", startup_script)["script"]
    initial_last_apply_id = api("GET", manifest + "/last-apply")["apply_id"]

    marker = unique_marker()
    soul_content = f"Apply acceptance persona: {marker}\n"
    rules_content = f"# Apply Acceptance Rules\nMarker: {marker}\n"
    resource_dir = "apply-acceptance-" + sim_api.run_id
    resource_path = resource_dir + "/payload.txt"
    resource_content = f"apply-acceptance-resource:{marker}\n"
    resource_bytes = resource_content.encode("utf-8")
    script_body = f"#!/bin/sh\nprintf '%s\\n' '{marker}'\n"

    def wait_apply(accepted, desc):
        apply_id = accepted["apply_id"]
        assert apply_id, f"{desc} did not return apply_id"

        def settled():
            row = api("GET", manifest + "/applies/" + apply_id)
            return row["result"] != "RUNNING", row

        row = sim_api.wait_until(settled, timeout=180, desc=desc)
        e2e_recorder.expect(f"{desc} identity", row["apply_id"], apply_id)
        e2e_recorder.expect(f"{desc} succeeded", row["result"], "SUCCEEDED")
        return row

    def clear_manifest():
        api("DELETE", manifest)
        stored = api("GET", manifest)
        assert stored["document"] == "" and stored["size_bytes"] == 0

    def remove_resource_tree():
        for target in (resource_path, resource_dir):
            response = binary_api.delete(resources, params={"path": target})
            assert response.status_code in (200, 404), (
                f"delete {target}: HTTP {response.status_code}"
            )
        api("GET", resources + "/stat", 404, path=resource_path)
        assert (
            binary_api.get(
                resources + "/download", params={"path": resource_path}
            ).status_code
            == 404
        )
        api("GET", resources + "/stat", 404, path=resource_dir)

    def restore_script():
        if original_script:
            api("PUT", startup_script, body={"script": original_script})
            assert api("GET", startup_script)["script"] == original_script
        else:
            api("DELETE", startup_script)
            assert api("GET", startup_script)["size_bytes"] == 0

    def restore_identities():
        api("PUT", soul, body={"content": original_soul})
        api("PUT", rules, body={"content": original_rules})
        assert api("GET", soul)["content"] == original_soul
        assert api("GET", rules)["content"] == original_rules

    resource_registry.register("apply acceptance identities", soul, restore_identities)
    resource_registry.register(
        "apply acceptance startup script", startup_script, restore_script
    )
    resource_registry.register(
        "apply acceptance resource tree", resource_dir, remove_resource_tree
    )
    resource_registry.register("apply acceptance manifest", manifest, clear_manifest)

    doc_v1 = yaml.safe_dump(
        {
            "schema_version": 1,
            "manifest": {
                "identity": [
                    {"type": "SOUL.md", "content": soul_content},
                    {"type": "RULES.md", "content": rules_content},
                ],
                "resources": [
                    {"path": resource_path, "content": resource_content},
                ],
            },
            "script": {"body": script_body},
        },
        sort_keys=False,
    )

    # Dry-run preview must validate and plan without persisting or mutating device state.
    preview = api("PUT", manifest, body={"document": doc_v1}, dry_run="true")
    e2e_recorder.expect(
        "dry-run preview accepted without apply id",
        (preview["apply_id"], preview["result"], preview["state"]["kind"]),
        ("", "SUCCEEDED", "manifest"),
    )
    planned_entries = {(e["category"], e["name"]) for e in preview["entries"]}
    e2e_recorder.expect(
        "dry-run plans all declared categories",
        {
            ("identity", "SOUL.md"),
            ("identity", "RULES.md"),
            ("resources", resource_path),
            ("script", "script"),
        }.issubset(planned_entries),
        True,
    )
    e2e_recorder.expect(
        "dry-run preserves last-apply",
        api("GET", manifest + "/last-apply")["apply_id"],
        initial_last_apply_id,
    )
    api("GET", resources + "/stat", 404, path=resource_path)
    e2e_recorder.expect(
        "dry-run preserves device SOUL", api("GET", soul)["content"], original_soul
    )
    e2e_recorder.expect(
        "dry-run preserves startup script",
        api("GET", startup_script)["script"],
        original_script,
    )

    # Real PUT persists the document verbatim and starts an apply run.
    stored = api("PUT", manifest, body={"document": doc_v1})
    e2e_recorder.expect(
        "manifest PUT started apply", stored["apply"]["result"], "RUNNING"
    )
    first_report = wait_apply(stored["apply"], "multi-category manifest apply")
    first_apply_id = first_report["apply_id"]

    last_apply = api("GET", manifest + "/last-apply")
    e2e_recorder.expect(
        "last-apply records accepted manifest run",
        (last_apply["apply_id"], last_apply["result"], last_apply["state"]["kind"]),
        (first_apply_id, "SUCCEEDED", "manifest"),
    )
    e2e_recorder.expect(
        "manifest persisted verbatim", api("GET", manifest)["document"], doc_v1
    )

    # Cross-service downstream device & script readback must match persisted bytes exactly.
    e2e_recorder.expect(
        "device SOUL bytes match manifest", api("GET", soul)["content"], soul_content
    )
    e2e_recorder.expect(
        "device RULES bytes match manifest", api("GET", rules)["content"], rules_content
    )
    listed_identity = {
        row["type"]: row["exists"]
        for row in api("GET", bot_path + "/identity")["files"]
    }
    e2e_recorder.expect(
        "device identity index reports SOUL and RULES present",
        (listed_identity.get("SOUL"), listed_identity.get("RULES")),
        (True, True),
    )
    e2e_recorder.expect(
        "device resource stat matches byte length",
        api("GET", resources + "/stat", path=resource_path)["size"],
        len(resource_bytes),
    )
    downloaded = binary_api.get(resources + "/download", params={"path": resource_path})
    e2e_recorder.expect(
        "device resource bytes match manifest",
        (downloaded.status_code, downloaded.content == resource_bytes),
        (200, True),
    )
    stored_script = api("GET", startup_script)
    e2e_recorder.expect(
        "startup script matches manifest bytes",
        (stored_script["script"], stored_script["size_bytes"]),
        (script_body, len(script_body.encode("utf-8"))),
    )

    # Explicit POST /apply must accept (202) and converge idempotently.
    reapplied = wait_apply(
        api("POST", manifest + "/apply", expected_status=202),
        "explicit manifest re-apply",
    )
    e2e_recorder.expect(
        "explicit re-apply mints new apply id",
        reapplied["apply_id"] != first_apply_id,
        True,
    )
    e2e_recorder.expect(
        "device SOUL preserved after re-apply",
        api("GET", soul)["content"],
        soul_content,
    )
    redownloaded = binary_api.get(
        resources + "/download", params={"path": resource_path}
    )
    e2e_recorder.expect(
        "device resource preserved after re-apply",
        (redownloaded.status_code, redownloaded.content == resource_bytes),
        (200, True),
    )

    # Invalid manifest must be refused all-or-nothing (422) without disturbing persisted or device state.
    invalid_doc = yaml.safe_dump(
        {
            "schema_version": 1,
            "manifest": {
                "identity": [{"type": "MEMORY.md", "content": "reserved-engine-state"}]
            },
        }
    )
    api("PUT", manifest, 422, body={"document": invalid_doc})
    e2e_recorder.expect(
        "422 refusal preserves persisted manifest",
        api("GET", manifest)["document"],
        doc_v1,
    )
    e2e_recorder.expect(
        "422 refusal preserves last-apply",
        api("GET", manifest + "/last-apply")["apply_id"],
        reapplied["apply_id"],
    )
    e2e_recorder.expect(
        "422 refusal preserves device SOUL", api("GET", soul)["content"], soul_content
    )

    # Revert via manifest convergence: restore SOUL, omit RULES, empty resources and clear script.
    revert_identity = [{"type": "SOUL.md", "content": original_soul}]
    if original_rules:
        revert_identity.append({"type": "RULES.md", "content": original_rules})
    doc_revert = yaml.safe_dump(
        {
            "schema_version": 1,
            "manifest": {
                "identity": revert_identity,
                "resources": [],
            },
            "script": {"body": original_script} if original_script else None,
        },
        sort_keys=False,
    )
    reverted = wait_apply(
        api("PUT", manifest, body={"document": doc_revert})["apply"],
        "revert manifest apply",
    )
    e2e_recorder.expect(
        "revert apply advances last-apply",
        api("GET", manifest + "/last-apply")["apply_id"],
        reverted["apply_id"],
    )
    e2e_recorder.expect(
        "reverted device SOUL converges", api("GET", soul)["content"], original_soul
    )
    e2e_recorder.expect(
        "reverted device RULES converges", api("GET", rules)["content"], original_rules
    )
    if not original_rules:
        reverted_identity = {
            row["type"]: row["exists"]
            for row in api("GET", bot_path + "/identity")["files"]
        }
        e2e_recorder.expect(
            "omitted RULES reported absent", reverted_identity.get("RULES"), False
        )
    api("GET", resources + "/stat", 404, path=resource_path)
    e2e_recorder.expect(
        "reverted device resource removed",
        binary_api.get(
            resources + "/download", params={"path": resource_path}
        ).status_code,
        404,
    )
    reverted_script = api("GET", startup_script)
    e2e_recorder.expect(
        "reverted startup script converges",
        (reverted_script["script"], reverted_script["size_bytes"]),
        (original_script, len(original_script.encode("utf-8"))),
    )
    clear_manifest()


@e2e_case(
    id="BACKEND-GOLDEN-APPLY-ACCEPTANCE-002",
    suite="backend-apply-acceptance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/genome/revisions:capture",
        "POST /openapi/v1/bots/{bot_id}/genome/revisions",
        "GET /openapi/v1/bots/{bot_id}/genome/revisions/{rev}",
        "GET /openapi/v1/bots/{bot_id}/genome/content/{digest}",
        "POST /openapi/v1/bots/{bot_id}/genome/promotions",
        "GET /openapi/v1/bots/{bot_id}/genome/promotions/{promotion_id}",
        "GET /openapi/v1/bots/{bot_id}/genome/refs",
        "GET /openapi/v1/bots/{bot_id}/config-manifest/last-apply",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
    ],
    summary="Promote a patched genome revision through the apply engine, verify byte-exact device SOUL readback against stored content, then roll back via CAS promotion",
)
def test_genome_promotion_apply_acceptance_and_rollback(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    genome = bot_path + "/genome"
    soul = bot_path + "/identity/SOUL"

    original_soul = api("GET", soul)["content"]
    anchor = next(line for line in original_soul.splitlines() if line.strip())
    base = api("POST", genome + "/revisions:capture", 201)

    def promote(revision_id, *, expected_revision, reason):
        promotion = api(
            "POST",
            genome + "/promotions",
            201,
            body={
                "revision": revision_id,
                "expected_revision": expected_revision,
                "reason": reason,
            },
        )

        def settled():
            row = api("GET", genome + "/promotions/" + promotion["id"])
            return row["status"] != "applying", row

        row = sim_api.wait_until(settled, timeout=180, desc=reason)
        e2e_recorder.expect(f"{reason} applied", row["status"], "applied")
        return row

    def restore_soul():
        if api("GET", soul)["content"] != original_soul:
            api("PUT", soul, body={"content": original_soul})
        assert api("GET", soul)["content"] == original_soul

    resource_registry.register("genome rollback SOUL restoration", soul, restore_soul)

    marker = unique_marker()
    patch = {
        "patch_schema": 1,
        "base": base["id"],
        "rationale": "Apply acceptance genome promotion check",
        "evidence": ["feedback:" + sim_api.run_id],
        "ops": [
            {
                "op": "file.edit",
                "target": "persona/SOUL.md",
                "edits": [
                    {
                        "kind": "insert_after",
                        "anchor": anchor,
                        "content": "Genome apply acceptance marker: " + marker,
                    }
                ],
            }
        ],
    }
    patched = api(
        "POST", genome + "/revisions", 201, body={"status": "draft", "patch": patch}
    )
    e2e_recorder.expect("patched revision parent", patched["parent"], base["id"])

    revision_doc = api("GET", genome + "/revisions/" + patched["id"])
    soul_digest = next(
        entry["digest"]
        for entry in revision_doc["spec"]["persona"]
        if entry["type"] == "SOUL.md"
    )
    persisted_blob = binary_api.get(genome + "/content/" + soul_digest)
    e2e_recorder.expect("persisted genome blob status", persisted_blob.status_code, 200)
    e2e_recorder.expect(
        "persisted genome blob carries marker",
        marker.encode("utf-8") in persisted_blob.content,
        True,
    )

    forward = promote(
        patched["id"],
        expected_revision=None,
        reason="forward genome promotion",
    )
    last_forward = api("GET", bot_path + "/config-manifest/last-apply")
    e2e_recorder.expect(
        "apply engine recorded forward genome promotion",
        (
            last_forward["result"],
            last_forward["state"]["kind"],
            last_forward["state"]["reference"],
        ),
        ("SUCCEEDED", "genome", forward["id"]),
    )
    forward_refs = {
        row["name"]: row["revision"] for row in api("GET", genome + "/refs")["refs"]
    }
    e2e_recorder.expect(
        "active ref points to patched revision",
        forward_refs.get("active"),
        patched["id"],
    )
    e2e_recorder.expect(
        "device SOUL bytes match persisted genome blob",
        api("GET", soul)["content"].encode("utf-8") == persisted_blob.content,
        True,
    )

    # Roll back to baseline with compare-and-swap on the active revision.
    rollback = promote(
        base["id"],
        expected_revision=patched["id"],
        reason="rollback genome promotion",
    )
    last_rollback = api("GET", bot_path + "/config-manifest/last-apply")
    e2e_recorder.expect(
        "apply engine recorded rollback genome promotion",
        (
            last_rollback["result"],
            last_rollback["state"]["kind"],
            last_rollback["state"]["reference"],
        ),
        ("SUCCEEDED", "genome", rollback["id"]),
    )
    rollback_refs = {
        row["name"]: row["revision"] for row in api("GET", genome + "/refs")["refs"]
    }
    e2e_recorder.expect(
        "refs converged on rollback",
        (rollback_refs.get("active"), rollback_refs.get("previous")),
        (base["id"], patched["id"]),
    )
    e2e_recorder.expect(
        "device SOUL converged to baseline bytes",
        api("GET", soul)["content"],
        original_soul,
    )
    recaptured = api("POST", genome + "/revisions:capture")
    e2e_recorder.expect(
        "recapture matches baseline revision",
        (recaptured["created"], recaptured["id"]),
        (False, base["id"]),
    )
