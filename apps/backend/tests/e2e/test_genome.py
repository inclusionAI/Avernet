import pytest

from avernet_e2e.marker import e2e_case


@pytest.fixture
def promote(bot_path, api, sim_api, e2e_recorder):
    genome = bot_path + "/genome"

    def publish(revision):
        promotion = api(
            "POST",
            genome + "/promotions",
            201,
            body={
                "revision": revision,
                "expected_revision": None,
                "reason": "Publish owner edit",
            },
        )

        def settled():
            row = api("GET", genome + "/promotions/" + promotion["id"])
            return row["status"] != "applying", row["status"]

        e2e_recorder.expect(
            "promotion applied",
            sim_api.wait_until(settled, desc="genome promotion"),
            "applied",
        )
        return promotion

    return publish


@e2e_case(
    id="BACKEND-GENOME-001",
    layer="simulator",
    suite="backend-genome",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/genome/revisions:capture",
        "GET /openapi/v1/bots/{bot_id}/genome/revisions/{rev}",
    ],
    summary="Recapture unchanged bot content and resolve the same revision",
)
def test_capture_is_idempotent(bot_path, api, sim_api, e2e_recorder):
    genome = bot_path + "/genome"
    first = api("POST", genome + "/revisions:capture", 201)
    repeat = api("POST", genome + "/revisions:capture")
    revision = api("GET", genome + f"/revisions/{first['id']}")
    e2e_recorder.expect(
        "duplicate capture", (repeat["created"], repeat["id"]), (False, first["id"])
    )
    e2e_recorder.expect("persisted revision", revision["revision"]["id"], first["id"])


@e2e_case(
    id="BACKEND-GENOME-002",
    layer="simulator",
    suite="backend-genome",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/genome/refs/draft",
        "GET /openapi/v1/bots/{bot_id}/genome/refs",
    ],
    summary="Reject stale draft ref creation and preserve the winning revision",
)
def test_draft_compare_and_swap(bot_path, sim_api, api, e2e_recorder):
    genome = bot_path + "/genome"
    revision = api("POST", genome + "/revisions:capture", 201)["id"]
    body = {"revision": revision, "expected_revision": None}
    api("PUT", genome + "/refs/draft", body=body)
    conflict = api("PUT", genome + "/refs/draft", 409, body=body)
    e2e_recorder.expect("conflict winner", conflict["current_revision"], revision)
    refs = api("GET", genome + "/refs")["refs"]
    e2e_recorder.expect(
        "draft pointer",
        [r["revision"] for r in refs if r["name"] == "draft"],
        [revision],
    )


@e2e_case(
    id="BACKEND-GENOME-003",
    suite="backend-genome",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/genome/revisions",
        "GET /openapi/v1/bots/{bot_id}/genome/revisions",
        "GET /openapi/v1/bots/{bot_id}/genome/revisions/{rev}/diff",
        "POST /openapi/v1/bots/{bot_id}/genome/promotions",
        "GET /openapi/v1/bots/{bot_id}/genome/promotions",
        "GET /openapi/v1/bots/{bot_id}/genome/promotions/{promotion_id}",
    ],
    summary="Patch a captured persona, promote it through the worker and recapture delivered content",
)
def test_promote_persona(bot_path, api, sim_api, e2e_recorder, promote):
    genome = bot_path + "/genome"
    first = api("POST", genome + "/revisions:capture", 201)
    note = "Respond concisely " + sim_api.run_id
    patch = {
        "patch_schema": 1,
        "base": first["id"],
        "rationale": "Update owner preferences",
        "evidence": ["feedback:" + sim_api.run_id],
        "ops": [
            {
                "op": "file.edit",
                "target": "persona/SOUL.md",
                "edits": [
                    {
                        "kind": "insert_after",
                        "anchor": "You are a deterministic E2E test bot.",
                        "content": note,
                    }
                ],
            }
        ],
    }
    second = api(
        "POST", genome + "/revisions", 201, body={"status": "draft", "patch": patch}
    )
    e2e_recorder.expect("revision parent", second["parent"], first["id"])
    revisions = api("GET", genome + "/revisions")["items"]
    e2e_recorder.expect(
        "revision indexed", second["id"] in [r["id"] for r in revisions], True
    )
    diff = api("GET", genome + f"/revisions/{second['id']}/diff", against=first["id"])
    e2e_recorder.expect(
        "persona change",
        [(c["gene"], c["kind"]) for c in diff["changes"]],
        [("persona/SOUL.md", "modified")],
    )
    promotion = promote(second["id"])
    rows = api("GET", genome + "/promotions")["items"]
    e2e_recorder.expect(
        "listed promotion target",
        [r["revision"] for r in rows if r["id"] == promotion["id"]],
        [second["id"]],
    )
    captured = api("POST", genome + "/revisions:capture")
    e2e_recorder.expect(
        "delivered content",
        (captured["created"], captured["id"]),
        (False, second["id"]),
    )


@e2e_case(
    id="BACKEND-GENOME-004",
    suite="backend-genome",
    layer="simulator",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/genome/content",
        "GET /openapi/v1/bots/{bot_id}/genome/content/{digest}",
    ],
    summary="Deduplicate a binary upload by digest and verify the original bytes",
)
def test_genome_content_digest(bot_path, sim_api, binary_api, e2e_recorder):
    import hashlib

    payload = bytes(range(256)) + sim_api.run_id.encode()
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    path = bot_path + "/genome/content"
    for status, created in ((201, True), (200, False)):
        response = binary_api.put(
            path, content=payload, headers={"Content-Type": "application/octet-stream"}
        )
        e2e_recorder.expect("upload status", response.status_code, status)
        result = response.json()["data"]
        e2e_recorder.expect(
            "content receipt",
            (result["digest"], result["size"], result["created"]),
            (digest, len(payload), created),
        )
    read = binary_api.get(path + "/" + digest)
    e2e_recorder.expect("download status", read.status_code, 200)
    e2e_recorder.expect("identical bytes", read.content == payload, True)


@e2e_case(
    id="BACKEND-GENOME-005",
    suite="backend-genome",
    layer="simulator",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/genome/policy",
        "GET /openapi/v1/bots/{bot_id}/genome/revisions/{rev}",
    ],
    summary="Toggle the persona pin in a new policy revision and preserve its predecessor",
)
def test_revision_policy(bot_path, api, sim_api, e2e_recorder, promote):
    base = bot_path + "/genome"
    first = api("POST", base + "/revisions:capture", 201)
    promote(first["id"])
    original = api("GET", base + "/revisions/" + first["id"])["policy"]
    pin = "persona/SOUL.md"
    policy = {**original, "pins": sorted(set(original["pins"]) ^ {pin})}
    next_rev = api("PUT", base + "/policy", 201, body=policy)
    read = api("GET", base + "/revisions/" + next_rev["id"])
    e2e_recorder.expect("policy parent", read["revision"]["parent"], first["id"])
    e2e_recorder.expect("new policy", read["policy"], policy)
    old = api("GET", base + "/revisions/" + first["id"])
    e2e_recorder.expect("original policy preserved", old["policy"], original)
