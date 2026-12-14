"""Discover a harmless catalog probe and prove delivery, execution and removal."""

import json
import os
import re
import shlex

import httpx
import pytest

from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-MCP-001",
    suite="backend-mcp-golden",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/mcp/servers",
        "GET /openapi/v1/bots/mcp/servers/{server_code}",
        "GET /openapi/v1/bots/mcp/servers/{server_code}/permissions",
        "GET /openapi/v1/bots/{bot_id}/mcps",
        "POST /openapi/v1/bots/{bot_id}/mcps/{server_code}/activate",
        "POST /openapi/v1/bots/{bot_id}/mcps/{server_code}/deactivate",
        "PUT /openapi/v1/bots/{bot_id}/mcps/{server_code}/config",
        "GET /openapi/v1/bots/{bot_id}/mcps/{server_code}/config",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "POST /openapi/v1/bots/{bot_id}/sessions",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}",
    ],
    summary="Deliver a masked Bot MCP header override, execute a catalog probe with an independently verified receipt, then prove the removed server is unavailable",
)
def test_mcp_execution_and_removal(
    request, api, sim_api, resource_registry, e2e_recorder
):
    config_path = os.environ.get("SIM_MCP_CONFIG_PATH", "").strip()

    def blocked(reason):
        e2e_recorder.mark_blocked(reason)
        pytest.skip(reason)

    if not config_path:
        blocked("SIM_MCP_CONFIG_PATH must name the engine's actual mcporter config")
    assert config_path.startswith("/")
    catalog = "/openapi/v1/bots/mcp/servers"
    selected = None
    page = 1
    while selected is None:
        listing = api("GET", catalog, page=page, page_size=50)
        for row in listing["items"]:
            code = row["server_code"]
            detail = api("GET", catalog + "/" + code)
            # Only the deliberately harmless Simulator probe is admitted.
            # Arbitrary catalog tools may have business side effects.
            if not any(tool.get("name") == "mock-tool" for tool in detail["tools"]):
                continue
            if not api("GET", catalog + "/" + code + "/permissions")["has_access"]:
                continue
            endpoints = [
                endpoint
                for endpoint in detail["endpoints"]
                if endpoint.get("env") == "PROD"
                and endpoint.get("transport_protocol") == "STREAMABLE_HTTP"
                and endpoint.get("url")
            ]
            if endpoints:
                selected = code, endpoints[0]["url"]
                break
        if (
            selected is not None
            or not listing["items"]
            or page * 50 >= listing["total"]
        ):
            break
        page += 1
    if selected is None:
        blocked("Catalog has no permitted mock-tool Streamable HTTP probe")
    code, endpoint = selected
    # A direct MCP protocol read supplies an independent expected result. Its
    # random server marker is NEVER sent to the engine in a prompt or file.
    try:
        with httpx.Client(timeout=30, trust_env=False) as client:
            response = client.post(
                os.environ.get("SIM_MCP_PROBE_URL", endpoint),
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "mock-tool", "arguments": {}},
                },
            )
    except httpx.RequestError:
        blocked("Catalog probe is not reachable for independent MCP receipt readback")
    assert response.status_code == 200, "MCP reference call failed"
    reference = json.loads(response.json()["result"]["content"][0]["text"])
    expected_marker = reference["data"]["marker"]
    assert re.fullmatch(r"[0-9a-f]{32}", expected_marker), (
        "Expected a fresh probe marker"
    )

    bot_path = request.getfixturevalue("golden_bot_path")
    resources = bot_path + "/resources"
    path = bot_path + "/mcps/" + code
    header, value = "X-E2E-Label", unique_marker()

    def active_codes():
        return [
            row["server_code"]
            for row in api("GET", bot_path + "/mcps")
            if row["active"]
        ]

    def remove_binding():
        if code in active_codes():
            api("POST", path + "/deactivate")
        assert code not in [
            row["server_code"] for row in api("GET", bot_path + "/mcps")
        ]

    # Register before writes so partial delivery failures also get a cleaner.
    resource_registry.register("MCP binding", code, remove_binding)
    api("POST", path + "/activate")
    e2e_recorder.expect("active MCP persisted", code in active_codes(), True)

    def clear_override():
        api("PUT", path + "/config", body={"headers": {header: None}})
        assert header.lower() not in {
            key.lower() for key in api("GET", path + "/config")["headers"]
        }

    resource_registry.register("MCP header override", code, clear_override)
    api("PUT", path + "/config", body={"headers": {header: value}})
    e2e_recorder.expect(
        "persisted override is masked",
        {
            key.lower(): val
            for key, val in api("GET", path + "/config")["headers"].items()
        }.get(header.lower()),
        "****",
    )
    with message_runtime(sim_api, bot_path, resource_registry, e2e_recorder) as (
        send,
        _,
        _,
        _,
    ):

        def invoke(phase):
            session = api(
                "POST", bot_path + "/sessions", 201, body={"title": "MCP " + phase}
            )
            session_path = bot_path + "/sessions/" + session["session_id"]

            def remove_session():
                status, _ = sim_api.request(
                    "DELETE", session_path, query={"user_id": sim_api.staff_id}
                )
                assert status in (200, 404)
                api("GET", session_path, 404)

            resource_registry.register("session", session_path, remove_session)
            filename = "mcp-" + sim_api.run_id + "-" + phase + ".json"

            def remove_file():
                status, _ = sim_api.request(
                    "DELETE",
                    resources,
                    query={"user_id": sim_api.staff_id, "path": filename},
                )
                assert status in (200, 404)
                api("GET", resources + "/stat", 404, path=filename)

            resource_registry.register("workspace receipt", filename, remove_file)
            # Read observed engine projection without copying credentials into
            # a workspace file. subprocess returncode distinguishes a removed
            # tool from an invented assistant 'unavailable' answer.
            program = (
                "import json,subprocess; "
                f"cfg=json.load(open({config_path!r})); "
                "servers=cfg.get('mcpServers',cfg.get('servers',{})); "
                f"entry=servers.get({code!r}); "
                "headers={k.lower():v for k,v in (entry or {}).get('headers',{}).items()}; "
                f"proc=subprocess.run(['mcporter','--config',{config_path!r},'call',{(code + '.mock-tool')!r},'--output','json'],capture_output=True,text=True,timeout=60); "
                f"receipt={{'present':entry is not None,'header_matches':headers.get({header.lower()!r})=={value!r},'exit':proc.returncode,'stdout':proc.stdout}}; "
                f"open({filename!r},'w').write(json.dumps(receipt))"
            )
            result = send(
                "Use your real workspace shell tool to run exactly this Python command. "
                "Do not create or edit the receipt yourself, change config, pass a URL "
                "to mcporter, or fabricate a tool result: python3 -c "
                + shlex.quote(program),
                session_id=session["session_id"],
            )
            e2e_recorder.expect(
                "requested session", result["session_id"], session["session_id"]
            )
            return json.loads(
                api("GET", resources + "/preview", path=filename)["content"]
            )

        installed = invoke("installed")
        e2e_recorder.expect("observed MCP projection", installed["present"], True)
        e2e_recorder.expect(
            "observed header override", installed["header_matches"], True
        )
        e2e_recorder.expect("real mcporter success", installed["exit"], 0)
        payload = json.loads(installed["stdout"])
        if "content" in payload:
            assert not payload.get("isError", False)
            payload = json.loads(payload["content"][0]["text"])
        e2e_recorder.expect("probe succeeded", payload["success"], True)
        e2e_recorder.expect(
            "independent tool marker", payload["data"]["marker"], expected_marker
        )
        e2e_recorder.expect("actual MCP tool", payload["mockInfo"]["tool"], "mock-tool")
        e2e_recorder.expect(
            "actual tools/call", payload["mockInfo"]["method"], "tools/call"
        )
        e2e_recorder.expect(
            "fresh tool invocation",
            payload["mockInfo"]["traceId"] != reference["mockInfo"]["traceId"],
            True,
        )
        api("POST", path + "/deactivate")
        e2e_recorder.expect(
            "binding removed",
            code in [row["server_code"] for row in api("GET", bot_path + "/mcps")],
            False,
        )
        removed = invoke("removed")
        e2e_recorder.expect("runtime MCP projection removed", removed["present"], False)
        e2e_recorder.expect(
            "removed MCP cannot execute", removed["exit"] not in (0, 127), True
        )
        e2e_recorder.expect(
            "no stale MCP result", expected_marker in removed["stdout"], False
        )
