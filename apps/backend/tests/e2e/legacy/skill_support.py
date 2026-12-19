"""Public HTTP package setup and LIFO cleanup for legacy skills."""

import io
import json
import zipfile

import pytest
from avernet_e2e.sim_client import ensure_owner_baseline_bot

from tests.e2e.legacy.bot_support import track_personal_baas


def data(response):
    status, payload = response
    assert status == 200, f"legacy HTTP {status}"
    assert payload["success"] is True
    return payload.get("data")


@pytest.fixture
def skill_bot(sim_api, resource_registry, e2e_recorder):
    ensure_owner_baseline_bot(sim_api, e2e_recorder, fail_mode="fail")
    handles = track_personal_baas(sim_api, resource_registry, e2e_recorder)
    status, _, bot = sim_api.create_bot_with_manifest(name_prefix="p2a")
    handles.add(bot)
    e2e_recorder.expect("Bot manifest accepted", status, 202)
    e2e_recorder.expect("Bot ready", sim_api.wait_bot_terminal(bot), "READY")
    return bot


@pytest.fixture
def local_package(skill_bot, sim_api, legacy_api, legacy_binary_api, resource_registry):
    name = "p2a-" + sim_api.run_id.lower()
    text = (
        f"---\nname: {name}\ndescription: Legacy package\n"
        "config:\n  - name: format\n    required: true\n---\nP2A marker\n"
    )
    locator = {
        "bot_id": skill_bot,
        "entity_id": sim_api.staff_id,
        "user_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("SKILL.md", text)
        package.writestr("notes.txt", "P2A auxiliary marker\n")
    response = legacy_binary_api.post(
        "/api/skills/upload",
        params=locator,
        files={"files": ("skill.zip", archive.getvalue(), "application/zip")},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    skill = payload["data"]
    sid = str(skill["id"])

    def remove():
        data(legacy_api("DELETE", "/api/skills/" + sid, query=locator))
        status, missing = legacy_api("GET", "/api/skills/" + sid, query=locator)
        if status == 500:
            # The legacy detail route reports a missing ID/link_name as HTTP 500.
            assert missing["detail"] == (
                f"Skill lookup failed: the identifier '{sid}' "
                "does not match any existing skill ID or link_name"
            )
        else:
            assert status == 404
            assert "not found" in str(missing).lower()
        remaining = data(legacy_api("GET", "/api/skills/user/my-skills", query=locator))
        assert sid not in [str(row["id"]) for row in remaining]

    resource_registry.register("local skill", sid, remove)
    replacement = text.replace("P2A marker", "P2A replacement marker")
    response = legacy_binary_api.post(
        "/api/skills/upload",
        params=locator,
        files=[
            ("files", ("SKILL.md", replacement, "text/markdown")),
            ("files", ("notes.txt", "P2A auxiliary marker\n", "text/plain")),
        ],
        data={"file_paths": json.dumps(["SKILL.md", "notes.txt"])},
    )
    assert response.status_code == 200 and response.json()["success"] is True
    assert str(response.json()["data"]["id"]) == sid
    return skill_bot, {**skill, "id": sid}, replacement, locator
