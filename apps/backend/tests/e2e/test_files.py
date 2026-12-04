import io
import zipfile


from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-FILES-001",
    layer="simulator",
    suite="backend-files",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/resources/mkdir",
        "POST /openapi/v1/bots/{bot_id}/resources/upload",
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
    files = {
        parent + "/notes.txt": b"top level",
        parent + "/nested/data.bin": bytes(range(256)),
    }
    for path, content in files.items():
        response = binary_api.post(
            resources + "/upload",
            params={"path": path},
            content=content,
            headers={"Content-Type": "application/octet-stream"},
        )
        e2e_recorder.expect("upload status", response.status_code, 201)
    response = binary_api.get(resources + "/download-dir", params={"path": parent})
    e2e_recorder.expect("download status", response.status_code, 200)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        e2e_recorder.expect("archive membership", sorted(names), sorted(files))
        for path, content in files.items():
            e2e_recorder.expect("file bytes", archive.read(path) == content, True)
