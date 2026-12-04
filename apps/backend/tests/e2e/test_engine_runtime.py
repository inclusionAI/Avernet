from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-ENGINE-001",
    suite="backend-engine",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/engine/available",
        "GET /openapi/v1/bots/engine/{bot_id}/available",
        "GET /openapi/v1/bots/{bot_id}/engine/capabilities",
        "GET /openapi/v1/bots/engine/{bot_id}/capabilities",
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "GET /openapi/v1/bots/engine/{bot_id}/status",
        "POST /openapi/v1/bots/{bot_id}/engine/restart",
    ],
    summary="Restart the active engine and reconcile engine identity and capabilities on both API versions",
)
def test_engine_restart(bot_path, api, sim_api, e2e_recorder):
    bot_id = bot_path.rsplit("/", 1)[1]
    current = bot_path + "/engine"
    legacy = "/openapi/v1/bots/engine/" + bot_id
    for root in (current, legacy):
        active = [r["engine"] for r in api("GET", root + "/available") if r["active"]]
        e2e_recorder.expect("active engine", active, ["openclaw"])
    capabilities = api("GET", current + "/capabilities")
    e2e_recorder.expect(
        "same capabilities", api("GET", legacy + "/capabilities"), capabilities
    )
    result = api("POST", current + "/restart")
    e2e_recorder.expect("restart target", result["bot_id"], bot_id)

    def running():
        status, result = sim_api.request(
            "GET", current + "/status", query={"user_id": sim_api.staff_id}
        )
        if status in (502, 503, 504):
            return False, status
        e2e_recorder.expect("engine status available", status, 200)
        data = result["data"]
        return data["running"], data["engine"]

    e2e_recorder.expect(
        "engine recovered",
        sim_api.wait_until(running, desc="engine restart"),
        "openclaw",
    )
    legacy_status = api("GET", legacy + "/status")
    e2e_recorder.expect(
        "legacy status",
        (legacy_status["running"], legacy_status["engine"]),
        (True, "openclaw"),
    )


@e2e_case(
    id="BACKEND-ENGINE-002",
    suite="backend-engine",
    layer="simulator",
    state="draft",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/startup-script",
        "GET /openapi/v1/bots/{bot_id}/startup-script",
        "DELETE /openapi/v1/bots/{bot_id}/startup-script",
    ],
    summary="Store a startup script, verify exact bytes and clear the script",
)
def test_startup_script(bot_path, api, sim_api, e2e_recorder):
    path = bot_path + "/startup-script"
    script = "#!/bin/sh\necho " + sim_api.run_id + "\n"
    api("PUT", path, body={"script": script})
    read = api("GET", path)
    e2e_recorder.expect(
        "stored script",
        (read["script"], read["size_bytes"]),
        (script, len(script.encode())),
    )
    api("DELETE", path)
    read = api("GET", path)
    e2e_recorder.expect("script cleared", (read["script"], read["size_bytes"]), ("", 0))


@e2e_case(
    id="BACKEND-ENGINE-003",
    suite="backend-engine",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/diagnostics/health-check",
        "GET /openapi/v1/bots/{bot_id}/diagnostics/health",
    ],
    summary="Start a health scan and poll its own diagnostic result",
)
def test_diagnostic_scan(bot_path, api, sim_api, e2e_recorder):
    base = bot_path + "/diagnostics"
    started = api("POST", base + "/health-check", 202)

    def scanned():
        result = api("GET", base + "/health", scan_id=str(started["scan_id"]))
        return result["status"] in ("scan_completed", "completed", "failed"), result

    result = sim_api.wait_until(scanned, desc="health scan")
    e2e_recorder.expect(
        "final scan",
        (result["found"], result["scan_id"], result["bot_id"]),
        (True, started["scan_id"], bot_path.rsplit("/", 1)[1]),
    )
    e2e_recorder.expect(
        "diagnosis completed", result["status"] in ("scan_completed", "completed"), True
    )


@e2e_case(
    id="BACKEND-ENGINE-004",
    suite="backend-engine",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/engine/default-model",
        "GET /openapi/v1/bots/{bot_id}/models",
        "GET /openapi/v1/bots/{bot_id}/models/{model_id}",
        "GET /openapi/v1/bots/models/{bot_id}",
        "GET /openapi/v1/bots/models/{bot_id}/{model_id}",
    ],
    summary="Resolve a listed runtime model by identifier through canonical and legacy paths",
)
def test_runtime_model_catalog(bot_path, api, sim_api, e2e_recorder):
    from urllib.parse import quote

    bot_id = bot_path.rsplit("/", 1)[1]
    modern = bot_path + "/models"
    legacy = "/openapi/v1/bots/models/" + bot_id
    rows = api("GET", modern)["items"]
    e2e_recorder.expect("runtime has model", bool(rows), True)
    selected = api("GET", bot_path + "/engine/default-model")["model_id"]
    resolved = api("GET", modern + "/" + quote(selected, safe="/"))
    e2e_recorder.expect("default model resolves", resolved["model_id"], selected)
    model = rows[0]
    e2e_recorder.expect(
        "legacy list",
        [r["model_id"] for r in api("GET", legacy)["items"]],
        [r["model_id"] for r in rows],
    )
    for path in (modern, legacy):
        detail = api("GET", path + "/" + quote(model["model_id"], safe="/"))
        e2e_recorder.expect(
            "same model",
            (detail["model_id"], detail["provider"]),
            (model["model_id"], model["provider"]),
        )


@e2e_case(
    id="BACKEND-ENGINE-005",
    suite="backend-engine",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/connection",
        "GET /openapi/v1/bots/connection/{bot_id}",
        "GET /openapi/v1/bots/{bot_id}/engine-version",
        "GET /openapi/v1/bots/{bot_id}/overview",
        "GET /openapi/v1/bots/{bot_id}/nodes",
        "GET /openapi/v1/bots/{bot_id}/status",
    ],
    summary="Resolve the ready engine through its connection, workspace observation and overview",
)
def test_runtime_views(bot_path, api, sim_api, e2e_recorder):
    bot_id = bot_path.rsplit("/", 1)[1]
    ready = api("GET", bot_path + "/status")
    e2e_recorder.expect("ready bot", ready["is_ready"], True)
    for path in (bot_path + "/connection", "/openapi/v1/bots/connection/" + bot_id):
        e2e_recorder.expect("connection engine", api("GET", path)["engine"], "openclaw")
    excluded = api("GET", bot_path + "/nodes", platform="absent-" + sim_api.run_id)
    e2e_recorder.expect("no nodes on absent platform", excluded, [])
    version = api("GET", bot_path + "/engine-version")
    e2e_recorder.expect(
        "observed workspace",
        (version["context"]["bot_id"], version["context"]["stage"]),
        (bot_id, "draft"),
    )
    overview = api("GET", bot_path + "/overview")
    e2e_recorder.expect("overview bot", overview["bot_id"], bot_id)


@e2e_case(
    id="BACKEND-ENGINE-006",
    suite="backend-engine",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/engine/config",
        "GET /openapi/v1/bots/{bot_id}/engine-config",
        "PUT /openapi/v1/bots/{bot_id}/engine/config",
        "PUT /openapi/v1/bots/{bot_id}/engine-config",
        "GET /openapi/v1/bots/{bot_id}/engine/default-config",
    ],
    summary="Restore factory configuration through one spelling and restore the original through its alias",
)
def test_factory_config_roundtrip(bot_path, api, sim_api, e2e_recorder):
    canonical = bot_path + "/engine/config"
    legacy = bot_path + "/engine-config"
    original = api("GET", canonical)
    factory = api("GET", bot_path + "/engine/default-config")["config"]
    api("PUT", canonical, body=factory)
    e2e_recorder.expect(
        "legacy reads factory defaults", api("GET", legacy) == factory, True
    )
    api("PUT", legacy, body=original)
    e2e_recorder.expect(
        "canonical reads original", api("GET", canonical) == original, True
    )
