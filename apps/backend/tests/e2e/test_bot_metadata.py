from avernet_e2e.marker import e2e_case
from avernet_e2e.recorder import AssertionRecord

# DataInitService allows three attempts. Two 60s no-content waits, 10s + 20s
# backoff and one 300s WS/LLM attempt take 450s. Allow 30s for overhead,
# leaving 420s of the 900s case budget for provisioning and cleanup.
DATA_INIT_WAIT_TIMEOUT_SECONDS = 480.0


@e2e_case(
    id="BACKEND-METADATA-001",
    suite="backend-bot-metadata",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/render-screens",
        "PATCH /openapi/v1/bots/{bot_id}/render-screens/{render_screen_id}",
        "GET /openapi/v1/bots/{bot_id}/render-screens",
        "DELETE /openapi/v1/bots/{bot_id}/render-screens/{render_screen_id}",
    ],
    summary="Replace a render screen bundle while preserving its identity, then remove it",
)
def test_screen_bundle_replacement(
    bot_path, api, sim_api, resource_registry, e2e_recorder
):
    screens = bot_path + "/render-screens"
    item = api(
        "POST",
        screens,
        201,
        body={"name": "Dashboard", "cdn_url": "https://example.test/v1.js"},
    )
    row_id = item["id"]
    path = f"{screens}/{row_id}"

    def remove():
        api("DELETE", path)
        remaining = api("GET", screens)["items"]
        assert row_id not in [r["id"] for r in remaining]

    resource_registry.register("screens", str(row_id), remove)
    update = {"name": "Updated dashboard", "cdn_url": "https://example.test/v2.js"}
    api("PATCH", path, body=update)
    rows = api("GET", screens)["items"]
    e2e_recorder.expect(
        "bundle replacement",
        [{k: r[k] for k in update} for r in rows if r["id"] == row_id],
        [update],
    )


@e2e_case(
    id="BACKEND-METADATA-002",
    suite="backend-bot-metadata",
    layer="simulator",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/avatar",
        "GET /openapi/v1/bots/{bot_id}/avatar",
        "GET /openapi/v1/bots/{bot_id}",
    ],
    summary="Update an avatar and verify the same image in bot detail",
)
def test_avatar_projection(bot_path, api, sim_api, e2e_recorder):
    url = f"https://example.test/{sim_api.run_id}/avatar.png"
    api("PUT", bot_path + "/avatar", body={"avatar_url": url})
    e2e_recorder.expect(
        "avatar resource", api("GET", bot_path + "/avatar")["avatar_url"], url
    )
    e2e_recorder.expect("bot detail avatar", api("GET", bot_path)["avatar_url"], url)


@e2e_case(
    id="BACKEND-METADATA-003",
    suite="backend-bot-metadata",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots",
        "GET /openapi/v1/bots/all",
        "GET /openapi/v1/bots/check-name",
        "POST /openapi/v1/bots/metadata/queries",
        "GET /openapi/v1/bots/{bot_id}/classification",
    ],
    summary="Reconcile a provisioned bot across owner inventory, name lookup and batch metadata",
)
def test_inventory_identity(bot_path, api, sim_api, e2e_recorder):
    root = "/openapi/v1/bots"
    bot = api("GET", bot_path)
    listed_call_types: dict[str, set[str]] = {}
    for path in (root, root + "/all"):
        rows = api("GET", path, keyword=bot["bot_name"])["items"]
        e2e_recorder.expect(
            "listed identity",
            [r["bot_id"] for r in rows if r["bot_name"] == bot["bot_name"]],
            [bot["bot_id"]],
        )
        listed_call_types[path] = {
            r.get("call_type") for r in rows if r["bot_id"] == bot["bot_id"]
        }
    check = api("GET", root + "/check-name", name=bot["bot_name"])
    e2e_recorder.expect("name reserved", check["exists"], True)
    identity = {"bot_id": bot["bot_id"], "owner_id": sim_api.staff_id}
    rows = api("POST", root + "/metadata/queries", body={"bots": [identity]})["items"]
    e2e_recorder.expect(
        "metadata locator", [{k: r[k] for k in identity} for r in rows], [identity]
    )
    e2e_recorder.expect("metadata call type", [r["call_type"] for r in rows], ["owner"])
    # 目录接口族对同一 Bot 的 Caller 标记必须同源同值：详情、两个列表与 metadata 一致。
    e2e_recorder.expect(
        "call type agrees across directory surfaces",
        {
            "detail": bot.get("call_type"),
            **listed_call_types,
            "metadata": {r.get("call_type") for r in rows},
        },
        {"detail": "owner", root: {"owner"}, root + "/all": {"owner"}, "metadata": {"owner"}},
    )
    classification = api("GET", bot_path + "/classification")
    e2e_recorder.expect(
        "same classification", classification["bot_type"], bot["bot_type"]
    )


@e2e_case(
    id="BACKEND-METADATA-004",
    suite="backend-bot-metadata",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/links",
        "GET /openapi/v1/bots/{bot_id}/links",
        "PUT /openapi/v1/bots/{bot_id}/links/{resource_id}",
        "DELETE /openapi/v1/bots/{bot_id}/links/{resource_id}",
    ],
    summary="Add a resource link, update its label, and remove it from the bot listing",
)
def test_resource_links(bot_path, api, sim_api, resource_registry, e2e_recorder):
    links = bot_path + "/links"
    url = f"https://example.test/{sim_api.run_id}/notes"
    created = api(
        "POST",
        links,
        body={"links": [{"url": url, "name": "Notes", "link_type": "dima"}]},
    )
    link_id = next(r["id"] for r in created if r["url"] == url)
    path = f"{links}/{link_id}"

    def remove():
        api("DELETE", path)
        remaining = api("GET", links)
        assert link_id not in [r["id"] for r in remaining]

    resource_registry.register("links", str(link_id), remove)
    api("PUT", path, body={"name": "Reviewed notes"})
    listed = [r for r in api("GET", links) if r["id"] == link_id]
    e2e_recorder.expect(
        "saved link", [(r["url"], r["name"]) for r in listed], [(url, "Reviewed notes")]
    )


@e2e_case(
    id="BACKEND-COPY-001",
    suite="backend-bot-copy",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/copy",
        "GET /openapi/v1/bots/{bot_id}",
        "POST /openapi/v1/bots/copy/{bot_id}/retry",
    ],
    summary="Copy a ready bot, correlate the destination ledger and retry the completed operation",
)
def test_copy_convergence(bot_path, api, sim_api, resource_registry, e2e_recorder):
    source = bot_path.rsplit("/", 1)[1]
    name = "copy-" + sim_api.run_id
    result = api(
        "POST",
        "/openapi/v1/bots/copy",
        body={
            "source_bot_id": source,
            "source_owner_id": sim_api.staff_id,
            "bot_name": name,
        },
    )
    dest = result["bot_id"]
    resource_registry.register(
        "copied bot", dest, lambda: sim_api.delete_bot_and_verify(dest)
    )
    e2e_recorder.expect("separate destination", dest != source, True)

    def copied():
        status, envelope = sim_api.request(
            "GET", "/openapi/v1/bots/" + dest, query={"user_id": sim_api.staff_id}
        )
        if status == 404:  # The copy acknowledgement can precede the destination row.
            return False, None
        assert status == 200, f"read copied Bot {dest}: HTTP {status}"
        bot = envelope["data"]
        state = bot["copy_state"]
        destination = (bot["bot_id"], bot["bot_name"], bot["status"])
        if state is not None:
            assert (state["source_bot_id"], state["operation_id"]) == (
                source,
                result["operation_id"],
            )
            return state["status"] == "FAILED", (*destination, state["status"])
        # The public projection drops copy_state after convergence.
        return bot["status"] == "ACTIVE", (*destination, None)

    destination = sim_api.wait_until(copied, desc="copy convergence")
    e2e_recorder.expect(
        "converged destination",
        destination,
        (dest, name, "ACTIVE", None),
    )
    retry = api("POST", f"/openapi/v1/bots/copy/{dest}/retry")
    e2e_recorder.expect(
        "completed retry",
        (retry["result"], retry["operation_id"]),
        ("terminal", result["operation_id"]),
    )


def _runtime_snapshot(api, bot_path):
    # Never copy device identifiers, response bodies or transport errors to evidence.
    try:
        snapshot = api("GET", bot_path + "/status")
        status = snapshot["status"]
        ready = snapshot["is_ready"]
    except Exception:
        return "unavailable"
    known = (
        "PENDING",
        "ACTIVE",
        "FAILED",
        "OFFLINE",
        "RELEASING",
        "RELEASED",
        "RECYCLED",
        "REACTIVATING",
    )
    lifecycle = status if status in known else "unknown"
    return f"{lifecycle}, is_ready={ready if isinstance(ready, bool) else 'unknown'}"


@e2e_case(
    id="BACKEND-INIT-001",
    suite="backend-data-init",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/data-init",
        "GET /openapi/v1/bots/{bot_id}/data-init",
    ],
    summary="Dispatch personal bot initialization and poll the persisted terminal state",
)
def test_bot_initialization(initialization_skill, bot_path, api, sim_api, e2e_recorder):
    path = bot_path + "/data-init"
    started = api("POST", path, body={"force": True})
    e2e_recorder.expect("dispatch acknowledged", started["status"], "in_progress")

    states = ["in_progress"]

    def initialized():
        row = api("GET", path)
        status = row["status"]
        if status in ("completed", "failed"):
            return True, row
        state = (
            status
            if status in ("not_started", "pending_init", "in_progress")
            else "unknown"
        )
        if state != states[-1]:
            states.append(state)
        return False, state

    try:
        final = sim_api.wait_until(
            initialized,
            timeout=DATA_INIT_WAIT_TIMEOUT_SECONDS,
            interval=3.0,
            desc="data initialization",
        )
    except TimeoutError:
        runtime = _runtime_snapshot(api, bot_path)
        detail = (
            f"budget={DATA_INIT_WAIT_TIMEOUT_SECONDS}s, "
            f"data-init={' -> '.join(states)}, runtime={runtime}"
        )
        e2e_recorder.assertions.append(
            AssertionRecord(
                id="data initialization timeout",
                passed=False,
                expected="completed",
                actual=detail,
            )
        )
        raise TimeoutError(f"Data initialization timed out ({detail})") from None
    e2e_recorder.expect(
        "completed initialization",
        (final["bot_id"], final["status"]),
        (bot_path.rsplit("/", 1)[1], "completed"),
    )


@e2e_case(
    id="BACKEND-MANAGED-001",
    suite="backend-managed-bots",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/template-queries",
        "POST /openapi/v1/bots/template-config-for-others",
        "POST /openapi/v1/bots/restart-for-others",
        "POST /openapi/v1/bots/status-for-others",
    ],
    summary="A bot owner cannot use application-only template management to inspect or restart the bot",
)
def test_managed_operations_refuse_user(bot_path, api, sim_api, e2e_recorder):
    target = {"bot_id": bot_path.rsplit("/", 1)[1], "owner_id": sim_api.staff_id}
    template = {"template_key": "e2e-managed"}
    before = api("GET", bot_path + "/status")
    for operation, body in (
        ("template-queries", template),
        ("template-config-for-others", {**target, **template}),
        ("status-for-others", {**template, "bots": [target]}),
        ("restart-for-others", {**target, **template}),
    ):
        result = api("POST", "/openapi/v1/bots/" + operation, 403, body=body)
        e2e_recorder.expect("no managed data " + operation, result, None)
    after = api("GET", bot_path + "/status")
    e2e_recorder.expect(
        "owner still sees original ready device",
        (after["device_id"], after["is_ready"]),
        (before["device_id"], True),
    )
