import os
from pathlib import Path

import pytest

from avernet_e2e.golden import marker_elf
from avernet_e2e.marker import e2e_case


@pytest.fixture
def cli_tool_executable(sim_api, e2e_recorder):
    override = os.getenv("SIM_TEST_CLI_TOOL_ELF")
    if not override:
        return marker_elf("e2e-cli-" + sim_api.run_id)
    path = Path(override)
    try:
        return path.read_bytes()
    except OSError as exc:
        reason = "SIM_TEST_CLI_TOOL_ELF must point to a readable x86-64 ELF fixture"
        e2e_recorder.mark_blocked(reason)
        raise RuntimeError(reason) from exc


@e2e_case(
    id="BACKEND-CLI-001",
    suite="backend-cli-tool-delivery",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/cli-tools",
        "GET /openapi/v1/bots/{bot_id}/cli-tools",
        "DELETE /openapi/v1/bots/{bot_id}/cli-tools/{name}",
    ],
    summary="Install a pinned test executable, reject duplicate installation and verify deletion",
)
def test_tool_installation(
    cli_tool_executable,
    bot_path,
    binary_api,
    api,
    sim_api,
    resource_registry,
    e2e_recorder,
):
    import hashlib

    root = bot_path + "/cli-tools"
    content = cli_tool_executable
    digest = "sha256:" + hashlib.sha256(content).hexdigest()
    name = "tool-" + sim_api.run_id.lower()

    def upload():
        return binary_api.post(
            root,
            files={"file": (name, content, "application/octet-stream")},
            data={"name": name, "digest": digest},
        )

    def entries():
        return [r for r in api("GET", root)["tools"] if r["name"] == name]

    e2e_recorder.expect("name available", entries(), [])
    response = upload()
    assert response.status_code == 200

    def remove():
        if entries():
            api("DELETE", root + "/" + name)
        api("DELETE", root + "/" + name, 404)
        assert not entries()

    resource_registry.register("installed tool", name, remove)
    e2e_recorder.expect("duplicate refused", upload().status_code, 409)
    e2e_recorder.expect(
        "original artifact",
        [(r["digest"], r["size_bytes"]) for r in entries()],
        [(digest, len(content))],
    )
    remove()
    e2e_recorder.expect("inventory cleared", entries(), [])
