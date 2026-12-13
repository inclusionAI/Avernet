"""Execute uploaded capabilities instead of accepting inventory as delivery proof."""

import hashlib
import io
import zipfile

from avernet_e2e.golden import marker_elf, message_runtime, unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-CAPABILITY-001",
    suite="backend-capability-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/skills",
        "POST /openapi/v1/bots/{bot_id}/skills/{skill_id}/activate",
        "POST /openapi/v1/bots/{bot_id}/skills/{skill_id}/deactivate",
        "DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/cli-tools",
        "DELETE /openapi/v1/bots/{bot_id}/cli-tools/{name}",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
    ],
    summary="Execute a local skill script and a pinned CLI, preserve an active direct owner on conflicting set admission, then switch owner and verify uninstall",
)
def test_local_skill_and_cli(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    name = "golden-" + sim_api.run_id.lower()
    tool = "cli-" + sim_api.run_id.lower()
    skill_marker, cli_marker = unique_marker(), unique_marker()
    resources = bot_path + "/resources"
    skill_receipt, cli_receipt = name + ".txt", tool + ".txt"
    probe = "probe-" + sim_api.run_id + ".txt"
    skill_path = set_path = ""
    installed_cli = False
    try:
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(
                "SKILL.md",
                f"---\nname: {name}\ndescription: Golden execution receipt\n---\nRun scripts/receipt.sh with sh; use its actual stdout as the receipt.\n",
            )
            archive.writestr(
                "scripts/receipt.sh", "#!/bin/sh\nprintf '%s' '" + skill_marker + "'\n"
            )
        response = binary_api.post(
            bot_path + "/skills",
            content=package.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        assert response.status_code == 201
        sid = response.json()["data"]["skill"]["skill_id"]
        skill_path = bot_path + "/skills/" + sid
        api("POST", skill_path + "/activate")
        item = api("POST", bot_path + "/skill-sets", 201, body={"name": name})
        set_path = bot_path + "/skill-sets/" + item["id"]
        binding = set_path + "/skills/" + sid
        # Current contract rejects simultaneous DIRECT and SKILL_SET owners.
        api("PUT", binding, 409)
        e2e_recorder.expect(
            "direct owner survives conflict", api("GET", skill_path)["active"], True
        )
        e2e_recorder.expect(
            "conflicting set remains empty", api("GET", set_path + "/skills"), []
        )
        executable = marker_elf(cli_marker)
        digest = "sha256:" + hashlib.sha256(executable).hexdigest()
        response = binary_api.post(
            bot_path + "/cli-tools",
            files={"file": (tool, executable, "application/octet-stream")},
            data={"name": tool, "digest": digest},
        )
        assert response.status_code == 200
        installed_cli = True
        with message_runtime(sim_api, bot_path, resource_registry, e2e_recorder) as (
            send,
            _,
            _,
            _,
        ):

            def invoke():
                # Expected markers appear only in uploaded artifacts, never in the prompt.
                send(
                    f"Use active skill {name}: read its SKILL.md and run its receipt script with sh. Write only the exact stdout to workspace {skill_receipt}. Then execute CLI {tool} by command name using PATH, write only its stdout to workspace {cli_receipt}. Use real tools."
                )
                e2e_recorder.expect(
                    "local skill executed",
                    api("GET", resources + "/preview", path=skill_receipt)["content"],
                    skill_marker,
                )
                e2e_recorder.expect(
                    "CLI executed on PATH",
                    api("GET", resources + "/preview", path=cli_receipt)["content"],
                    cli_marker + "\n",
                )

            invoke()
            api("POST", skill_path + "/deactivate")
            api("PUT", binding)
            e2e_recorder.expect(
                "set owns the skill",
                [r["skill_id"] for r in api("GET", set_path + "/skills")],
                [sid],
            )
            for path in (skill_receipt, cli_receipt):
                api("DELETE", resources, path=path)
            invoke()
            api("DELETE", binding)
            e2e_recorder.expect(
                "last set owner removed", api("GET", set_path + "/skills"), []
            )
            e2e_recorder.expect(
                "no remaining active owner", api("GET", skill_path)["active"], False
            )
            api("DELETE", bot_path + "/cli-tools/" + tool)
            installed_cli = False
            # Shell exit status provides deterministic negative execution evidence.
            send(
                f"Run `command -v {tool} >/dev/null 2>&1; printf '%s' $? > {probe}` in the workspace with a shell tool. Do not create the file yourself."
            )
            try:
                e2e_recorder.expect(
                    "uninstalled CLI cannot resolve on PATH",
                    api("GET", resources + "/preview", path=probe)["content"],
                    "1",
                )
            finally:
                api("DELETE", resources, path=probe)
    finally:
        if installed_cli:
            api("DELETE", bot_path + "/cli-tools/" + tool)
        if set_path:
            # Remove any partially installed binding before deactivating/deleting the set.
            for row in api("GET", set_path + "/skills"):
                api("DELETE", set_path + "/skills/" + row["skill_id"])
            if api("GET", set_path)["is_active"]:
                api("POST", set_path + "/deactivate")
            api("DELETE", set_path)
            api("GET", set_path, 404)
        if skill_path:
            if api("GET", skill_path)["active"]:
                api("POST", skill_path + "/deactivate")
            api("DELETE", skill_path)
            api("GET", skill_path, 404)
        for path in (skill_receipt, cli_receipt, probe):
            response = binary_api.delete(resources, params={"path": path})
            assert response.status_code in (200, 404)
            assert (
                binary_api.get(resources + "/stat", params={"path": path}).status_code
                == 404
            )
