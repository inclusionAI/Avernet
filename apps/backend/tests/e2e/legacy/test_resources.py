"""Legacy resource metadata, file bytes and session uploads over public HTTP."""

import hashlib
import io
import zipfile

import pytest

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked
from tests.e2e.legacy.skill_support import skill_bot as skill_bot

R = "/api/resources"
J = "/api/session-resources"


def metadata_snapshot(call, projection_snapshot, owner):
    paths = []

    def absent():
        for path in paths:
            call("GET", path, 404, query={"engine_type": "openclaw"})
        assert checked(call("GET", R)) == []
    projection_snapshot(owner, absent)
    return paths


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-001", suite="backend-legacy-resources",
    layer="service-api", state="ready",
    covers=["GET /api/resources/check-name", "GET /api/resources", "POST /api/resources/url",
            "POST /api/resources/node", "GET /api/resources/{}", "DELETE /api/resources/{}"],
    summary="Roundtrip URL/Node metadata and scoped lists; reject device-less deletion and restore the isolated snapshot",
)
def test_metadata(legacy_signed_api, projection_snapshot, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    paths = metadata_snapshot(call, projection_snapshot, owner)
    query = {"bot_id": "default", "entity_id": owner, "engine_type": "openclaw"}
    for kind, fields in (("url", {"url": "https://example.test/p2b"}),
                         ("node", {"node_address": "https://example.test/node", "path_alias": "node-alias"})):
        name = kind + "-" + owner
        check = {"name": name, "resource_type": kind}
        assert checked(call("GET", R + "/check-name", query=check))["available"] is True
        item = checked(call("POST", R + "/" + kind, body={"name": name, **fields}))
        path = R + "/" + str(item["id"])
        paths.append(path)
        assert item["resource_type"] == kind
        assert checked(call("GET", R + "/check-name", query=check))["available"] is False
        call("POST", R + "/" + kind, 409, body={"name": name, **fields})
        assert checked(call("GET", path, query=query))["name"] == name
        assert item["id"] in [row["id"] for row in checked(call("GET", R))]
        e2e_recorder.expect("owner list isolation", item["id"] in [row["id"] for row in checked(call("GET", R, actor=owner + "-outsider"))], False)
        call("DELETE", path, 500, query=query)
        e2e_recorder.expect("unbound deletion leaves metadata", checked(call("GET", path, query=query))["id"], item["id"])


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-002", suite="backend-legacy-resources",
    layer="service-api", state="ready",
    covers=["POST /api/resources/links", "PUT /api/resources/links/{}",
            "GET /api/resources/{}", "DELETE /api/resources/{}"],
    summary="Reject malformed link batches atomically and update a supported external link",
)
def test_links(legacy_signed_api, projection_snapshot, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    paths = metadata_snapshot(call, projection_snapshot, owner)
    before = checked(call("GET", R))
    link = {"url": "https://example.test/" + owner, "name": owner}
    for links in ({}, {"invalid": [link]}, {"dima": [link], "antcode": [link]}):
        call("POST", R + "/links", 400, body={"links": links})
        assert checked(call("GET", R)) == before
    item = checked(call("POST", R + "/links", body={"links": {"dima": [link]}}))[0]
    query = {"engine_type": "openclaw"}
    path = R + "/" + str(item["id"])
    paths.append(path)
    new = {"name": owner + "-updated", "url": link["url"] + "/updated", "link_type": "antcode"}
    updated = checked(call("PUT", R + "/links/" + item["id"], body=new))
    assert updated["id"] == item["id"]
    actual = checked(call("GET", path, query=query))
    e2e_recorder.expect("link update persisted", {key: actual[key] for key in new}, new)
    assert item["id"] not in [row["id"] for row in checked(call("GET", R, actor=owner + "-outsider"))]
    call("DELETE", path, 500, query=query)
    assert checked(call("GET", path, query=query))["id"] == item["id"]


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-003", suite="backend-legacy-resources",
    layer="service-api", state="ready",
    covers=["GET /api/session-resources/pending", "GET /api/session-resources",
            "GET /api/session-resources/referable-files"],
    summary="Empty session collections are actor and session scoped without repository seeding",
)
def test_session_empty_scopes(legacy_signed_api, backend_client, e2e_recorder):
    call, owner = legacy_signed_api
    for actor, session in ((owner, owner), (owner + "-other", owner), (owner, owner + "-other")):
        query = {"bot_id": "missing-" + owner, "session_key": session}
        for suffix in ("", "/pending", "/referable-files"):
            payload = call("GET", J + suffix, actor=actor, query=query)[1]
            e2e_recorder.expect("empty scoped files", payload["files"], [])
        assert call("GET", J, actor=actor, query={**query, "referable": True})[1]["files"] == []
    response = backend_client.get(J + "/pending", params={"bot_id": "missing", "session_key": owner})
    assert response.status_code == 401


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-004", suite="backend-legacy-resources",
    layer="service-api", state="ready",
    covers=["POST /api/session-resources/upload-intents", "POST /api/session-resources/upload-complete",
            "GET /api/session-resources/{}/materialize-status"],
    summary="Reject unsafe filenames before upload allocation and hide nonexistent transfer handles",
)
def test_session_validation(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    target = {"bot_id": "missing-" + owner, "session_key": owner}
    for filename in ("../escape.txt", "bad:name.txt", "bad\\name.txt"):
        payload = call("POST", J + "/upload-intents", 400, body={**target, "scope_type": "private", "engine_type": "openclaw", "files": [{"filename": filename}]})[1]
        e2e_recorder.expect("unsafe filename", payload["detail"], "invalid_filename")
    missing = "sr_missing-" + owner
    payload = call("POST", J + "/upload-complete", 404, body={**target, "resource_id": missing, "transfer_id": "not-issued"})[1]
    assert payload["detail"] == "resource_not_found"
    for actor in (owner, owner + "-outsider"):
        payload = call("GET", J + "/" + missing + "/materialize-status", 404, actor=actor, query=target)[1]
        assert payload["detail"] == "resource_not_found"
    assert call("GET", J, query=target)[1]["files"] == []


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-005", suite="backend-legacy-resources",
    layer="service-api", state="ready", covers=["POST /api/resources/upload-by-channel"],
    summary="Reject channel uploads without an owned IP binding and leave inventory unchanged",
)
def test_channel_guard(legacy_signed_api, resource_registry, e2e_recorder):
    call, _ = legacy_signed_api
    before = checked(call("GET", R))
    payload = call("POST", R + "/upload-by-channel", 404,
                   query={"ip": "192.0.2.254", "client_id": "p2b-unbound"},
                   files={"file": ("marker.txt", b"P2B channel", "text/plain")})[1]
    assert payload["detail"].startswith("Bot not found for ip=")
    e2e_recorder.expect("failed channel upload adds nothing", checked(call("GET", R)), before)


@pytest.fixture
def resource_workspace(skill_bot, sim_api, legacy_binary_api, resource_registry):
    client = legacy_binary_api
    locator = {"bot_id": skill_bot, "owner_id": sim_api.staff_id, "engine_type": "openclaw"}
    root = "p2b-" + sim_api.run_id
    response = client.post(R + "/files/mkdir", params=locator, data={"path": root})
    assert response.status_code == 200 and response.json()["success"] is True

    def remove():
        response = client.delete(R + "/files", params={**locator, "path": root})
        assert response.status_code == 200 and response.json()["success"] is True
        assert client.get(R + "/files/preview", params={**locator, "path": root + "/marker.txt"}).status_code == 404
        rows = client.get(R + "/files", params=locator).json()["items"]
        assert root not in [row["name"] for row in rows]
    resource_registry.register("workspace tree", root, remove)
    return client, locator, root


def upload(client, locator, directory, name, content, registry):
    response = client.post(R + "/files/upload", params={**locator, "path": directory},
                           files={"files": (name, content, "application/octet-stream")})
    assert response.status_code == 200 and response.json()["success"] is True
    path = directory + "/" + name
    query = {**locator, "path": path}
    def remove():
        if client.get(R + "/files/download", params=query).status_code == 200:
            deleted = client.delete(R + "/files", params=query)
            assert deleted.status_code == 200 and deleted.json()["success"] is True
        assert client.get(R + "/files/download", params=query).status_code == 404
    registry.register("workspace file", path, remove)
    return path


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-006", suite="backend-legacy-resources",
    layer="simulator", state="ready",
    covers=["POST /api/resources/files/mkdir", "POST /api/resources/files/upload", "GET /api/resources/files",
            "GET /api/resources/files/download", "GET /api/resources/files/preview", "DELETE /api/resources/files"],
    summary="Upload text and binary, compare exact bytes and preview limits, then verify deletion",
)
def test_live_file_bytes(resource_workspace, resource_registry, e2e_recorder):
    client, locator, root = resource_workspace
    original = client.get(R + "/files", params={**locator, "path": root})
    assert original.status_code == 200
    baseline = [(row["name"], row["is_dir"], row["size"]) for row in original.json()["items"]]
    contents = {"marker.txt": "P2B 中文 marker\n".encode(), "binary.png": b"\x00\xff\x80P2B"}
    for name, content in contents.items():
        path = upload(client, locator, root, name, content, resource_registry)
        query = {**locator, "path": path}
        response = client.get(R + "/files/download", params=query)
        e2e_recorder.expect("download bytes", (response.status_code, response.content == content), (200, True))
        if name.endswith("txt"):
            preview = client.get(R + "/files/preview", params=query)
            assert preview.status_code == 200
            assert preview.json()["data"]["content"].encode() == content
            assert client.get(R + "/files/preview", params={**query, "max_size": 1}).status_code == 413
        response = client.delete(R + "/files", params=query)
        assert response.status_code == 200 and response.json()["success"] is True
        for suffix in ("/download", "/preview"):
            assert client.get(R + "/files" + suffix, params=query).status_code == 404
    rows = client.get(R + "/files", params={**locator, "path": root}).json()["items"]
    e2e_recorder.expect("directory restored after file deletion",
                        sorted((row["name"], row["is_dir"], row["size"]) for row in rows), sorted(baseline))


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-007", suite="backend-legacy-resources",
    layer="simulator", state="ready",
    covers=["GET /api/resources/files/search", "GET /api/resources/files/download-dir",
            "DELETE /api/resources/files", "GET /api/resources/files/preview"],
    summary="Search nested files, verify ZIP paths and bytes, and reject a foreign actor's file access",
)
def test_live_search_archive(resource_workspace, sim_api, resource_registry, e2e_recorder):
    client, locator, root = resource_workspace
    files = {root + "/marker.txt": b"P2B marker", root + "/nested/child.txt": b"P2B nested"}
    for path, content in files.items():
        name = path.removeprefix(root + "/")
        upload(client, locator, root, name, content, resource_registry)
    search = client.get(R + "/files/search", params={**locator, "path": root, "keyword": "marker"})
    assert search.status_code == 200
    assert root + "/marker.txt" in str(search.json())
    response = client.get(R + "/files/download-dir", params={**locator, "path": root})
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        e2e_recorder.expect("archive membership", sorted(names), sorted(files))
        assert all(archive.read(name) == files[name] for name in names)
    outsider = sim_api.clone_as(staff_id="outsider-" + sim_api.run_id)
    for method, suffix in (("GET", "/preview"), ("DELETE", "")):
        status, _ = outsider.request(method, R + "/files" + suffix, query={**locator, "path": root + "/marker.txt"})
        assert status == 403
    assert client.get(R + "/files/preview", params={**locator, "path": root + "/marker.txt"}).json()["data"]["content"] == "P2B marker"


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-008", suite="backend-legacy-resources",
    layer="simulator", state="ready",
    covers=["POST /api/resources/folder", "POST /api/resources/file", "GET /api/resources/{}/download",
            "GET /api/resources/{}/preview", "GET /api/resources/{}", "DELETE /api/resources/{}"],
    summary="Create legacy folder and file IDs, reconcile parent path, bytes and deleted handles",
)
def test_live_legacy_ids(skill_bot, sim_api, legacy_binary_api, resource_registry, e2e_recorder):
    client = legacy_binary_api
    query = {"bot_id": skill_bot, "entity_id": sim_api.staff_id, "engine_type": "openclaw"}
    root = "p2b-id-" + sim_api.run_id

    def request(method, path, status=200, **kwargs):
        response = client.request(method, path, params={**query, **kwargs.pop("query", {})}, **kwargs)
        assert response.status_code == status, f"legacy ID HTTP {response.status_code}"
        return response

    locator = {"bot_id": skill_bot, "owner_id": sim_api.staff_id, "engine_type": "openclaw"}
    marker = "data/" + root + "/marker.txt"

    def physically_absent(is_folder):
        if is_folder:
            response = client.get(R + "/files", params={**locator, "path": "data"})
            assert response.status_code == 200
            return root not in {entry["name"] for entry in response.json()["items"]}, "directory"
        response = client.get(R + "/files/download", params={**locator, "path": marker})
        assert response.status_code in (200, 404)
        return response.status_code == 404, response.status_code

    def track(item, *, is_folder=False):
        path = R + "/" + item["id"]
        def remove():
            detail = client.get(path, params=query)
            if detail.status_code == 200 and detail.json()["data"]["status"] != "deleted":
                response = request("DELETE", path)
                assert response.json()["success"] is True
            detail = client.get(path, params=query)
            assert detail.status_code == 404 or (
                detail.status_code == 200 and detail.json()["data"]["status"] == "deleted"
            )
            rows = request("GET", R).json()["data"]
            assert item["id"] not in [row["id"] for row in rows]
            sim_api.wait_until(lambda: physically_absent(is_folder), timeout=30, interval=1,
                               desc="device workspace cleanup")
        resource_registry.register("legacy file", item["id"], remove)
        return path

    folder = request("POST", R + "/folder", data={"path": root}).json()["data"]
    folder_path = track(folder, is_folder=True)
    content = "P2B legacy 中文\n".encode()
    result = request("POST", R + "/file", query={"parent_path": root}, files={"files": ("marker.txt", content, "text/plain")}).json()
    assert result["success"] is True and result["total"] == 1
    item = result["data"][0]
    path = track(item)
    outsider = sim_api.clone_as(staff_id="outsider-" + sim_api.run_id)
    status, _ = outsider.request("GET", path, query={**query, "user_id": outsider.staff_id})
    e2e_recorder.expect("foreign resource detail denied", status in (403, 404), True, note=f"HTTP {status}")
    assert item["path"] == root + "/marker.txt"
    assert request("GET", path).json()["data"]["id"] == item["id"]
    e2e_recorder.expect("legacy download bytes", request("GET", path + "/download").content == content, True)
    preview = request("GET", path + "/preview").json()["data"]
    assert preview["content"].encode() == content and preview["size"] == len(content)
    device = client.get(R + "/files/download", params={**locator, "path": marker})
    assert device.status_code == 200 and device.content == content
    assert not physically_absent(True)[0]
    request("DELETE", path)
    sim_api.wait_until(lambda: physically_absent(False), timeout=30, interval=1,
                       desc="legacy file removed before parent deletion")
    for suffix in ("", "/download", "/preview"):
        request("GET", path + suffix, 404)
    request("DELETE", folder_path)


@pytest.fixture
def ready_session_resource(skill_bot, sim_api, legacy_api, resource_registry, e2e_recorder):
    import httpx
    from urllib.parse import urlsplit, urlunsplit

    target = {"bot_id": skill_bot, "session_key": "p2b-session-" + sim_api.run_id}
    content = ("P2B session 中文 " + sim_api.run_id).encode()
    digest = hashlib.sha256(content).hexdigest()
    status, payload = legacy_api("POST", J + "/upload-intents", body={**target, "scope_type": "private", "engine_type": "openclaw",
        "files": [{"filename": "session.txt", "size_bytes": len(content), "content_hash": digest}]})
    if status == 502 and payload.get("detail") == "session_file_upstream_unavailable":
        e2e_recorder.mark_blocked("Session upload provider unavailable: Backend HTTP 502 session_file_upstream_unavailable")
    assert status == 200, f"intent HTTP {status}"
    item = payload["files"][0]
    path = J + "/" + item["resource_id"]

    def remove():
        status, result = legacy_api("DELETE", path, query=target)
        assert status == 200 and result["status"] == "deleted"
        status, result = legacy_api("GET", path + "/materialize-status", query=target)
        assert status == 200 and result["status"] == "deleted"
        assert item["resource_id"] not in [row["resource_id"] for row in legacy_api("GET", J, query=target)[1]["files"]]
    resource_registry.register("session resource", item["resource_id"], remove)
    assert item["status"] == "upload_url_issued"
    # The grant uses the cluster BaaS hostname. Keep its path/query capability
    # in memory and substitute only the externally reachable origin.
    import os
    origin = urlsplit(os.environ["SIM_BAAS_URL"])
    grant = urlsplit(item["upload_url"])
    url = item["upload_url"]
    if grant.hostname and grant.hostname.startswith("secbaas-simulator."):
        url = urlunsplit((origin.scheme, origin.netloc, grant.path, grant.query, grant.fragment))
    with httpx.Client(timeout=60, trust_env=False) as uploader:
        try:
            response = uploader.request(item["http_method"], url, content=content)
        except httpx.HTTPError as exc:
            pytest.fail("granted upload failed: " + type(exc).__name__, pytrace=False)
        assert response.status_code in (200, 201, 204), f"upload HTTP {response.status_code}"
    status, mismatch = legacy_api("POST", J + "/upload-complete", body={**target, "resource_id": item["resource_id"], "transfer_id": "wrong"})
    assert status == 409 and mismatch["detail"] == "transfer_id_mismatch"
    complete = {**target, "resource_id": item["resource_id"], "transfer_id": item["transfer_id"]}
    assert legacy_api("POST", J + "/upload-complete", body=complete)[0] == 200

    def ready():
        status, state = legacy_api("GET", path + "/materialize-status", query=target)
        assert status == 200
        return state["status"] == "ready", state
    state = sim_api.wait_until(ready, timeout=180, desc="session materialized")
    e2e_recorder.expect("materialized content metadata", (state["content_hash"], state["size_bytes"]), (digest, len(content)))
    return target, item, path, content, complete


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-009", suite="backend-legacy-resources",
    layer="simulator", state="draft",
    covers=["POST /api/session-resources/upload-intents", "POST /api/session-resources/upload-complete",
            "GET /api/session-resources/{}/materialize-status", "GET /api/session-resources/pending",
            "GET /api/session-resources/referable-files"],
    summary="Upload through the granted HTTP URL, materialize bytes and reconcile pending to referable",
)
def test_live_session_materialization(ready_session_resource, legacy_api, resource_registry, e2e_recorder):
    target, item, path, _, complete = ready_session_resource
    for suffix, expected in (("/pending", False), ("/referable-files", True)):
        status, payload = legacy_api("GET", J + suffix, query=target)
        assert status == 200
        e2e_recorder.expect("session collection transition", item["resource_id"] in [row["resource_id"] for row in payload["files"]], expected)
    repeated = legacy_api("POST", J + "/upload-complete", body=complete)
    assert repeated[0] == 200 and repeated[1]["resource_id"] == item["resource_id"]
    assert repeated[1]["task_version"] == legacy_api("GET", path + "/materialize-status", query=target)[1]["task_version"]


@e2e_case(
    id="BACKEND-LEGACY-RESOURCES-010", suite="backend-legacy-resources",
    layer="simulator", state="draft",
    covers=["POST /api/session-resources/{}/reference", "GET /api/session-resources/{}/content",
            "DELETE /api/session-resources/{}", "GET /api/session-resources/{}/materialize-status",
            "GET /api/session-resources"],
    summary="Reference exact session bytes, enforce actor/session isolation and verify soft-delete tombstones",
)
def test_live_session_reference(ready_session_resource, legacy_api, legacy_binary_api, sim_api, e2e_recorder):
    target, item, path, content, _ = ready_session_resource
    status, reference = legacy_api("POST", path + "/reference", body={**target, "insert_id": sim_api.run_id})
    assert status == 200 and reference["insert_id"] == sim_api.run_id
    e2e_recorder.expect("reference identity and hash", (reference["resource_id"], reference["content_hash"]),
                        (item["resource_id"], hashlib.sha256(content).hexdigest()))
    for disposition in ("inline", "attachment"):
        response = legacy_binary_api.get(path + "/content", params={**target, "disposition": disposition})
        e2e_recorder.expect("session content bytes", (response.status_code, response.content == content), (200, True))
        assert disposition in response.headers["content-disposition"]
    outsider = sim_api.clone_as(staff_id="outsider-" + sim_api.run_id)
    assert outsider.request("GET", path + "/materialize-status", query=target)[0] == 404
    assert legacy_api("GET", path + "/materialize-status", query={**target, "session_key": "other"})[0] == 404
    assert legacy_api("DELETE", path, query=target)[1]["status"] == "deleted"
    for method, suffix, body in (("GET", "/content", None), ("POST", "/reference", {**target, "insert_id": "deleted"})):
        status, payload = legacy_api(method, path + suffix, body=body, query=target)
        assert status == 409 and payload["detail"] == "resource_not_ready"
    assert item["resource_id"] not in [row["resource_id"] for row in legacy_api("GET", J, query=target)[1]["files"]]
