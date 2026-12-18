from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-MCP-001",
    suite="backend-mcp-catalog",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/mcp/tenants",
        "GET /openapi/v1/bots/mcp/servers",
        "GET /openapi/v1/bots/mcp/servers/{server_code}",
        "GET /openapi/v1/bots/mcp/servers/{server_code}/permissions",
        "POST /openapi/v1/bots/market/mcp-servers",
    ],
    summary="Resolve a permitted marketplace server and reconcile tenant and filtered search results",
)
def test_catalog_identity(api, baseline, sim_api, e2e_recorder):
    root = "/openapi/v1/bots"
    code = baseline("SIM_TEST_MCP_CODE", default="simulator.mcp.allowed")
    server = root + "/mcp/servers/" + code
    detail = api("GET", server)
    listed = api("GET", root + "/mcp/servers", keyword=code)["items"]
    matches = api("POST", root + "/market/mcp-servers", body={"server_codes": [code]})[
        "items"
    ]
    e2e_recorder.expect(
        "filtered market identity",
        [(r["server_code"], r["name"]) for r in matches],
        [(code, detail["name"])],
    )
    e2e_recorder.expect(
        "directory identity",
        (code, detail["name"]) in [(r["server_code"], r["name"]) for r in listed],
        True,
    )
    tenants = api("GET", root + "/mcp/tenants")
    e2e_recorder.expect(
        "market tenant recognized",
        detail["tenant"] in [r["code"] for r in tenants],
        True,
    )
    e2e_recorder.expect(
        "baseline permission", api("GET", server + "/permissions")["has_access"], True
    )


@e2e_case(
    id="BACKEND-MCP-002",
    suite="backend-mcp-activation",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/mcps",
        "POST /openapi/v1/bots/{bot_id}/mcps/{server_code}/activate",
        "POST /openapi/v1/bots/{bot_id}/mcps/{server_code}/deactivate",
        "PUT /openapi/v1/bots/{bot_id}/mcps/{server_code}/config",
        "GET /openapi/v1/bots/{bot_id}/mcps/{server_code}/config",
    ],
    summary="Activate a bot capability, patch and clear its redacted override, then remove it",
)
def test_activation_and_config(bot_path, api, baseline, sim_api, e2e_recorder):
    code = baseline("SIM_TEST_MCP_CODE", default="simulator.mcp.allowed")
    root = bot_path + "/mcps"
    path = root + "/" + code
    api("POST", path + "/activate")
    e2e_recorder.expect(
        "active binding",
        code in [r["server_code"] for r in api("GET", root) if r["active"]],
        True,
    )
    config = path + "/config"
    header = "X-E2E-Label"
    api("PUT", config, body={"headers": {header: "fixture-value"}})
    redacted = api("GET", config)["headers"]
    e2e_recorder.expect(
        "override masked",
        {k.lower(): v for k, v in redacted.items()}.get(header.lower()) == "****",
        True,
    )
    api("PUT", config, body={"headers": {header: None}})
    e2e_recorder.expect(
        "override cleared",
        header.lower() in [k.lower() for k in api("GET", config)["headers"]],
        False,
    )
    api("POST", path + "/deactivate")
    e2e_recorder.expect(
        "binding removed", code in [r["server_code"] for r in api("GET", root)], False
    )


@e2e_case(
    id="BACKEND-MCP-003",
    suite="backend-mcp-user-settings",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/mcp/servers/{server_code}/config",
        "PUT /openapi/v1/bots/mcp/servers/{server_code}/config",
        "GET /openapi/v1/bots/mcp/servers/{server_code}/config-groups",
        "PUT /openapi/v1/bots/mcp/servers/{server_code}/config-groups",
    ],
    summary="Reject invalid endpoint environment in both configuration representations and preserve user defaults",
)
def test_invalid_environment_preserves_defaults(api, baseline, sim_api, e2e_recorder):
    server = "/openapi/v1/bots/mcp/servers/" + baseline(
        "SIM_TEST_MCP_CODE", default="simulator.mcp.allowed"
    )
    basic = server + "/config"
    groups = server + "/config-groups"
    before = api("GET", basic)
    scoped = api("GET", groups)
    api("PUT", basic, 422, body={"endpoint_env": "UNKNOWN"})
    api(
        "PUT",
        groups,
        422,
        body={
            "endpoint_env": "UNKNOWN",
            "transport_protocol": None,
            "params": [],
            "url_rules": [],
        },
    )
    e2e_recorder.expect("defaults preserved", api("GET", basic) == before, True)
    e2e_recorder.expect("group rules preserved", api("GET", groups) == scoped, True)
