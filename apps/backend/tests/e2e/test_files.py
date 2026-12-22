import io
import zipfile
from base64 import b64decode


from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-FILES-001",
    layer="simulator",
    suite="backend-files",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/resources/mkdir",
        "POST /openapi/v1/bots/{bot_id}/resources/upload",
        "GET /openapi/v1/bots/{bot_id}/resources/search",
        "GET /openapi/v1/bots/{bot_id}/resources/download-dir",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
    ],
    summary="Upload nested files and verify the directory archive preserves paths and bytes",
)
def test_directory_archive(bot_path, api, sim_api, track, binary_api, e2e_recorder):
    resources = bot_path + "/resources"
    parent = "archive-" + sim_api.run_id
    api("POST", resources + "/mkdir", 201, path=parent)
    track("directory", resources, read_path=resources + "/stat", path=parent)
    api("POST", resources + "/mkdir", 201, path=parent + "/nested")
    pixel = b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNoAAAAggCBd81ytgAAAABJRU5ErkJggg=="
    )
    files = {
        parent + "/notes.txt": b"top level",
        parent + "/nested/pixel.png": pixel,
    }
    for path, content in files.items():
        response = binary_api.post(
            resources + "/upload",
            params={"path": path},
            content=content,
            headers={"Content-Type": "application/octet-stream"},
        )
        e2e_recorder.expect("upload status", response.status_code, 201)
    search = api("GET", resources + "/search", keyword="pixel")
    e2e_recorder.expect(
        "nested search path",
        [item["path"] for item in search["items"]],
        [parent + "/nested/pixel.png"],
    )
    e2e_recorder.expect(
        "copy path is absolute",
        search["items"][0]["absolute_path"].endswith("/" + parent + "/nested/pixel.png"),
        True,
    )
    response = binary_api.get(resources + "/download-dir", params={"path": parent})
    e2e_recorder.expect("download status", response.status_code, 200)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        e2e_recorder.expect("archive membership", sorted(names), sorted(files))
        for path, content in files.items():
            e2e_recorder.expect("file bytes", archive.read(path) == content, True)


@e2e_case(
    id="BACKEND-FILES-002",
    suite="backend-workspace-files",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/resources/mkdir",
        "POST /openapi/v1/bots/resources/upload",
        "GET /openapi/v1/bots/resources",
        "GET /openapi/v1/bots/resources/download",
        "GET /openapi/v1/bots/resources/preview",
        "GET /openapi/v1/bots/resources/stat",
        "DELETE /openapi/v1/bots/resources",
        "GET /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/resources/download",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
    ],
    summary="Upload through the compatibility route, verify file metadata and bytes on both routes plus a missing file, then delete the tree",
)
def test_workspace_compatibility(
    bot_path, api, sim_api, track, binary_api, e2e_recorder
):
    modern = bot_path + "/resources"
    legacy = "/openapi/v1/bots/resources"
    locator = {"bot_id": bot_path.rsplit("/", 1)[1]}
    directory = "compat-" + sim_api.run_id
    api("POST", legacy + "/mkdir", 201, path=directory, **locator)
    track("directory", legacy, read_path=modern + "/stat", path=directory, **locator)
    name = "notes.txt"
    path = directory + "/" + name
    content = "workspace " + sim_api.run_id
    uploaded = binary_api.post(
        legacy + "/upload",
        params={**locator, "path": path},
        content=content.encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    e2e_recorder.expect("file uploaded", uploaded.status_code, 201)
    for root, query in ((legacy, locator), (modern, {})):
        rows = api("GET", root, path=directory, **query)["items"]
        e2e_recorder.expect(
            "directory entry",
            [(r["name"], r["size"]) for r in rows if r["name"] == name],
            [(name, len(content))],
        )
        e2e_recorder.expect(
            "stored size",
            api("GET", root + "/stat", path=path, **query)["size"],
            len(content),
        )
        e2e_recorder.expect(
            "preview",
            api("GET", root + "/preview", path=path, **query)["content"],
            content,
        )
        response = binary_api.get(root + "/download", params={**query, "path": path})
        e2e_recorder.expect(
            "download",
            (response.status_code, response.content == content.encode()),
            (200, True),
        )

    missing = binary_api.get(modern + "/download", params={"path": directory + "/absent.txt"})
    body = missing.json()
    e2e_recorder.expect(
        "missing workspace file envelope",
        (missing.status_code, body["code"], body["message"], body["data"]),
        (404, 404000, "Not Found", None),
    )


@e2e_case(
    id="BACKEND-IDENTITY-001",
    suite="backend-workspace-identity",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/identity/{bot_id}",
        "GET /openapi/v1/bots/identity/{bot_id}/{file_type}",
        "PUT /openapi/v1/bots/identity/{bot_id}/{file_type}",
        "GET /openapi/v1/bots/{bot_id}/identity",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
    ],
    summary="Update a disposable bot persona through both route families and cross-read the exact contents",
)
def test_identity_cross_read(bot_path, api, sim_api, e2e_recorder):
    old = "/openapi/v1/bots/identity/" + bot_path.rsplit("/", 1)[1]
    modern = bot_path + "/identity"
    for writer, reader in ((old, modern), (modern, old)):
        content = "Owner notes " + sim_api.run_id + " " + writer
        api("PUT", writer + "/SOUL", body={"content": content})
        files = api("GET", reader)["files"]
        e2e_recorder.expect(
            "persona listed", sum(r["type"] == "SOUL" for r in files), 1
        )
        e2e_recorder.expect(
            "persona contents", api("GET", reader + "/SOUL")["content"], content
        )
