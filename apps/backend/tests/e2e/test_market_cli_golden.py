"""Reconcile a real catalog CLI from SkillSet ownership to runtime removal."""

import re
import shlex

import pytest

from avernet_e2e.golden import message_runtime
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-MARKET-CLI-001",
    suite="backend-market-cli-golden",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/market/clis",
        "GET /openapi/v1/bots/market/clis/{cli_code}",
        "GET /openapi/v1/bots/{bot_id}/clis",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/activate",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
    ],
    summary="Discover a Market CLI, persist active SkillSet ownership, observe successful installation and shell resolution, then verify uninstall",
)
def test_market_cli_delivery(
    golden_bot_path, api, sim_api, resource_registry, e2e_recorder
):
    bot = golden_bot_path
    catalog = "/openapi/v1/bots/market/clis"
    existing = {row["cli_code"] for row in api("GET", bot + "/clis")}
    package = None
    page = 1
    while package is None:
        result = api("GET", catalog, page_no=page, page_size=100)
        for row in result["items"]:
            # Never adopt or uninstall a default or preinstalled package.
            if row["is_public"] and row["cli_code"] not in existing:
                package = api("GET", catalog + "/" + row["cli_code"])
                break
        if package is not None or not result["has_more"]:
            break
        page += 1
    if package is None:
        e2e_recorder.mark_blocked("No public non-default Market CLI catalog seed")
        pytest.skip("A public Market CLI outside the Bot defaults is required")
    code = package["cli_code"]
    command = package["command"]
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", command), (
        "Catalog command must name one executable"
    )
    item = api(
        "POST",
        bot + "/skill-sets",
        201,
        body={"name": "market-golden-" + sim_api.run_id},
    )
    path = bot + "/skill-sets/" + item["id"]

    def remove_set():
        if api("GET", path)["is_active"]:
            api("POST", path + "/deactivate")
        api("DELETE", path)
        api("GET", path, 404)

    resource_registry.register("Market CLI SkillSet", item["id"], remove_set)
    members = path + "/clis"
    binding = members + "/" + code

    def delivered(installed):
        rows = [row for row in api("GET", bot + "/clis") if row["cli_code"] == code]
        if not rows:
            return not installed, rows
        row = rows[0]
        assert row["delivery_status"] not in ("failed", "cancelled"), (
            "Market CLI delivery failed or was cancelled"
        )
        return (
            row["desired"] == installed
            and row["installed"] == installed
            and row["delivery_status"] == "succeeded",
            rows,
        )

    def unbind():
        if any(row["cli_code"] == code for row in api("GET", members)):
            api("DELETE", binding)
        assert all(row["cli_code"] != code for row in api("GET", members))
        sim_api.wait_until(
            lambda: delivered(False), timeout=180, desc="Market CLI runtime uninstall"
        )

    api("PUT", binding)
    resource_registry.register("Market CLI binding", code, unbind)
    api("POST", path + "/activate")
    e2e_recorder.expect("active Set persisted", api("GET", path)["is_active"], True)
    e2e_recorder.expect(
        "catalog CLI persisted",
        [row["cli_code"] for row in api("GET", members)],
        [code],
    )
    sim_api.wait_until(
        lambda: delivered(True), timeout=180, desc="Market CLI runtime install"
    )
    resources = bot + "/resources"
    receipt = "market-cli-" + sim_api.run_id + ".txt"

    def remove_receipt():
        status, _ = sim_api.request(
            "DELETE",
            resources,
            query={"user_id": sim_api.staff_id, "path": receipt},
        )
        assert status in (200, 404)
        api("GET", resources + "/stat", 404, path=receipt)

    with message_runtime(sim_api, bot, resource_registry, e2e_recorder) as runtime:
        resource_registry.register("CLI shell receipt", receipt, remove_receipt)

        def probe(expected):
            script = (
                "command -v " + shlex.quote(command) + " >/dev/null 2>&1; "
                "printf '%s' $? > " + shlex.quote(receipt)
            )
            runtime[0](
                "Use a real shell tool in the workspace to run this exact script: "
                + script
                + ". Do not create or edit the receipt yourself."
            )
            e2e_recorder.expect(
                "CLI shell resolution " + expected,
                api("GET", resources + "/preview", path=receipt)["content"],
                expected,
            )

        probe("0")
        unbind()
        e2e_recorder.expect("CLI membership removed", api("GET", members), [])
        # Avoid accepting the installation receipt as fresh negative evidence.
        api("DELETE", resources, path=receipt)
        probe("1")
