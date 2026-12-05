from pathlib import Path

import pytest

from avernet_e2e.marker import e2e_case


@pytest.fixture
def cli_tool_executable(sim_api, baseline, e2e_recorder):
    # Check that this is a Simulator run before requiring its binary fixture.
    path = Path(baseline("SIM_TEST_CLI_TOOL_ELF"))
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


@e2e_case(
    id="BACKEND-CLI-002",
    suite="backend-market-cli-installation",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/market/clis",
        "POST /openapi/v1/bots/{bot_id}/clis",
        "GET /openapi/v1/bots/{bot_id}/clis",
        "DELETE /openapi/v1/bots/{bot_id}/clis/{cli_code}",
        "GET /openapi/v1/bots/{bot_id}/cli-operations",
        "GET /openapi/v1/bots/{bot_id}/cli-operations/{operation_id}",
        "POST /openapi/v1/bots/{bot_id}/clis/{cli_code}/install/cancel",
        "POST /openapi/v1/bots/{bot_id}/clis/{cli_code}/uninstall/cancel",
    ],
    summary="Install a marketplace CLI asynchronously and reconcile its operation with runtime inventory and removal",
)
def test_market_cli_delivery(bot_path, api, baseline, sim_api, e2e_recorder):
    code = baseline("SIM_TEST_CLI_CODE")
    market = api("GET", "/openapi/v1/bots/market/clis", keyword=code)["items"]
    e2e_recorder.expect("available CLI", code in [r["name"] for r in market], True)
    bindings = bot_path + "/clis"
    operation = bot_path + "/cli-operations"

    def installed():
        return code in [r["cli_code"] for r in api("GET", bindings)]

    e2e_recorder.expect("initially absent", installed(), False)
    accepted = api("POST", bindings, 202, body={"cli_code": code}, **{"async": True})

    def wait_for_operation(ack):
        def finished():
            record = api("GET", operation + "/" + ack["operation_id"])
            return record["status"] != "running", record

        return sim_api.wait_until(finished, desc="CLI operation completion")

    result = wait_for_operation(accepted)
    e2e_recorder.expect(
        "installation complete",
        (result["cli_code"], result["status"], installed()),
        (code, "succeeded", True),
    )
    target = bindings + "/" + code
    e2e_recorder.expect("no operation running", api("GET", operation), None)
    for action in ("install", "uninstall"):
        api("POST", target + "/" + action + "/cancel", 409)
    removal = api("DELETE", target, 202, **{"async": True})
    e2e_recorder.expect(
        "uninstall completed", wait_for_operation(removal)["status"], "succeeded"
    )
    e2e_recorder.expect("removed from runtime", installed(), False)
