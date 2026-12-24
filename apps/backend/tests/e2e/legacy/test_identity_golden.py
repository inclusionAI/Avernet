"""R1C4/R1C5 Legacy Identity & Collaborator Golden Journey over /api/*."""

from __future__ import annotations

import os

from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked
from tests.e2e.legacy.publication_support import http_publication as http_publication

C = "/api/bot/collaborator"


def _release_lock(client, locator):
    status, result = client.request(
        "POST",
        C + "/lock/release",
        body={**locator, "force": True},
    )
    assert status == 200 and (
        result.get("success") is True or result.get("error_code") == 404
    ), f"legacy lock release failed: HTTP {status} payload={result!r}"
    info = checked(client.request("GET", C + "/lock/info", query=locator))
    assert info["locked"] is False and info["lock"] is None


def _identity_read(client, path, *, actor_id):
    status, payload = client.request("GET", path, query={"user_id": actor_id})
    return status, payload


def _identity_write(client, path, content, *, actor_id):
    status, payload = client.request(
        "PUT",
        path,
        query={"user_id": actor_id},
        body={"content": content},
    )
    return status, payload


@e2e_case(
    id="BACKEND-LEGACY-IDENTITY-GOLDEN-001",
    suite="backend-legacy-identity-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/bot/collaborator/add",
        "GET /api/bot/collaborator/list",
        "POST /api/bot/collaborator/check_permission",
        "POST /api/bot/collaborator/lock/acquire",
        "POST /api/bot/collaborator/lock/release",
        "GET /api/bot/collaborator/lock/info",
        "POST /api/bot/collaborator/remove",
        "POST /api/bot/collaborator/leave",
        "GET /api/bots/by-owner-or-collaborator",
        "GET /api/bots/{bot_id}/status",
        "GET /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
        "PUT /api/identity/{entity_type}/{entity_id}/bot/{bot_id}/{file_type}",
    ],
    summary=(
        "Grant legacy admin collaboration, verify lock-guarded SOUL.md write with "
        "owner/collaborator readback and outsider isolation, then prove immediate "
        "warm-session rejection on both owner removal and self-exit"
    ),
)
def test_legacy_collaborator_identity_write_and_warm_revocation(
    http_publication,
    sim_api,
    legacy_api,
    resource_registry,
    e2e_recorder,
):
    editor_id = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    outsider_id = os.environ.get("SIM_OUTSIDER_STAFF_ID", "003")
    assert len({sim_api.staff_id, editor_id, outsider_id}) == 3
    editor = sim_api.clone_as(staff_id=editor_id)
    outsider = sim_api.clone_as(staff_id=outsider_id)

    # Provision a disposable ready service Bot; http_publication registers
    # Backend 404 and BaaS 404 LIFO cleanup in resource_registry.
    journey = http_publication
    journey.create()
    bot_id = journey.bot_id
    locator = {"bot_id": bot_id, "owner_id": sim_api.staff_id}
    soul_path = f"/api/identity/staff/{sim_api.staff_id}/bot/{bot_id}/SOUL.md"
    status_path = f"/api/bots/{bot_id}/status"

    status, initial = _identity_read(sim_api, soul_path, actor_id=sim_api.staff_id)
    e2e_recorder.expect("initial SOUL.md readable", status, 200)
    e2e_recorder.expect("initial SOUL.md success", initial["success"], True)
    original_content = initial["content"]

    # Register LIFO teardown so lock release -> collaborator removal -> persona
    # restoration always execute before http_publication deletes the Bot.
    def restore_soul():
        put_status, put_payload = _identity_write(
            sim_api, soul_path, original_content, actor_id=sim_api.staff_id
        )
        assert put_status == 200 and put_payload["success"] is True
        get_status, get_payload = _identity_read(
            sim_api, soul_path, actor_id=sim_api.staff_id
        )
        assert get_status == 200 and get_payload["content"] == original_content

    def remove_remaining_collaborators():
        rows = checked(sim_api.request("GET", C + "/list", query=locator))[
            "collaborators"
        ]
        for row in rows:
            checked(sim_api.request("POST", C + "/remove", body={"id": row["id"]}))
        remaining = checked(sim_api.request("GET", C + "/list", query=locator))[
            "collaborators"
        ]
        assert remaining == []

    resource_registry.register("legacy persona restore", soul_path, restore_soul)
    resource_registry.register(
        "legacy collaborators", bot_id, remove_remaining_collaborators
    )
    resource_registry.register(
        "legacy edit lock", bot_id, lambda: _release_lock(sim_api, locator)
    )

    # ---------- R1C4: Grant -> Lock Handoff -> Real Write -> Cross-Read ----------
    grant = checked(
        sim_api.request(
            "POST",
            C + "/add",
            body={**locator, "user_id": editor_id, "role": "admin"},
        )
    )
    grant_id = grant["id"]
    rows = checked(sim_api.request("GET", C + "/list", query=locator))["collaborators"]
    e2e_recorder.expect(
        "persisted legacy admin grant",
        [(row["user_id"], row["role"]) for row in rows if row["id"] == grant_id],
        [(editor_id, "admin")],
    )
    perm = checked(
        editor.request(
            "POST",
            C + "/check_permission",
            body={**locator, "required_level": "ADMIN"},
        )
    )
    e2e_recorder.expect(
        "editor has ADMIN permission",
        (perm["has_permission"], perm["level"]),
        (True, "ADMIN"),
    )
    editor_bots = checked(editor.request("GET", "/api/bots/by-owner-or-collaborator"))[
        "items"
    ]
    e2e_recorder.expect(
        "bot visible in editor inventory",
        bot_id in [row["bot_id"] for row in editor_bots],
        True,
    )

    # /add acquires the edit lock for the owner; release it so the editor can
    # prove lock enforcement before acquiring the lock for its write.
    _release_lock(sim_api, locator)

    marker_1 = unique_marker()
    unlocked_status, unlocked_payload = _identity_write(
        editor, soul_path, marker_1, actor_id=editor_id
    )
    e2e_recorder.expect("write without lock rejected", unlocked_status, 423)
    e2e_recorder.expect(
        "write without lock error_code", unlocked_payload.get("error_code"), 423
    )

    acquired = checked(editor.request("POST", C + "/lock/acquire", body=locator))
    e2e_recorder.expect(
        "editor acquired edit lock",
        (acquired["acquired"], acquired["lock"]["holder_user_id"]),
        (True, editor_id),
    )
    lock_info = checked(sim_api.request("GET", C + "/lock/info", query=locator))
    e2e_recorder.expect(
        "owner sees editor lock holder",
        (lock_info["locked"], lock_info["lock"]["holder_user_id"]),
        (True, editor_id),
    )

    write_status, write_payload = _identity_write(
        editor, soul_path, marker_1, actor_id=editor_id
    )
    e2e_recorder.expect("authorized editor legacy write", write_status, 200)
    e2e_recorder.expect(
        "authorized editor write success", write_payload["success"], True
    )

    # Warm both read and write authorization paths on the editor session and
    # confirm owner and editor read back identical bytes.
    ed_status, ed_read = _identity_read(editor, soul_path, actor_id=editor_id)
    e2e_recorder.expect(
        "editor reads own marker",
        (ed_status, ed_read["success"], ed_read["content"]),
        (200, True, marker_1),
    )
    own_status, own_read = _identity_read(sim_api, soul_path, actor_id=sim_api.staff_id)
    e2e_recorder.expect(
        "owner reads editor marker",
        (own_status, own_read["success"], own_read["content"]),
        (200, True, marker_1),
    )

    # Outsider isolation: spoofed query user_id must not bypass authenticated actor.
    out_get_status, out_get_payload = _identity_read(
        outsider, soul_path, actor_id=sim_api.staff_id
    )
    e2e_recorder.expect("outsider GET rejected", out_get_status, 403)
    e2e_recorder.expect("outsider GET no content", "content" in out_get_payload, False)
    out_put_status, out_put_payload = _identity_write(
        outsider, soul_path, "outsider-overwrite-" + marker_1, actor_id=sim_api.staff_id
    )
    e2e_recorder.expect("outsider PUT rejected", out_put_status in (403, 423), True)
    e2e_recorder.expect("outsider PUT no content", "content" in out_put_payload, False)
    _, after_outsider = _identity_read(sim_api, soul_path, actor_id=sim_api.staff_id)
    e2e_recorder.expect(
        "outsider attempts preserve bytes", after_outsider["content"], marker_1
    )

    # ---------- R1C5 (Part 1): Owner Revocation on Warmed Session ----------
    removed = checked(sim_api.request("POST", C + "/remove", body={"id": grant_id}))
    e2e_recorder.expect("collaborator removed", removed["deleted"], True)
    e2e_recorder.expect(
        "collaborator list empty after remove",
        checked(sim_api.request("GET", C + "/list", query=locator))["collaborators"],
        [],
    )
    revoked_perm = checked(
        editor.request(
            "POST",
            C + "/check_permission",
            body={**locator, "required_level": "ADMIN"},
        )
    )
    e2e_recorder.expect(
        "revoked permission is NONE",
        (revoked_perm["has_permission"], revoked_perm["level"]),
        (False, "NONE"),
    )
    editor_bots_after = checked(
        editor.request("GET", "/api/bots/by-owner-or-collaborator")
    )["items"]
    e2e_recorder.expect(
        "bot absent from revoked editor inventory",
        bot_id in [row["bot_id"] for row in editor_bots_after],
        False,
    )

    # Immediately reuse the warmed editor session (even before clearing the
    # stale lock) and verify writes and reads are rejected without corruption.
    for attempt in range(2):
        rev_status, rev_payload = _identity_write(
            editor,
            soul_path,
            f"revoked-overwrite-{attempt}-{marker_1}",
            actor_id=editor_id,
        )
        e2e_recorder.expect(f"warm editor write revoked {attempt}", rev_status, 403)
        e2e_recorder.expect(
            f"warm editor write error_code {attempt}",
            rev_payload.get("error_code"),
            403,
        )
        e2e_recorder.expect(
            f"warm editor write no content {attempt}", "content" in rev_payload, False
        )
    rev_get_status, rev_get_payload = _identity_read(
        editor, soul_path, actor_id=editor_id
    )
    e2e_recorder.expect("warm editor read revoked", rev_get_status, 403)
    e2e_recorder.expect(
        "warm editor read no content", "content" in rev_get_payload, False
    )

    _, intact_read = _identity_read(sim_api, soul_path, actor_id=sim_api.staff_id)
    e2e_recorder.expect(
        "revoked writes preserve SOUL.md bytes", intact_read["content"], marker_1
    )
    runtime_status = checked(
        legacy_api("GET", status_path, query={"owner_id": sim_api.staff_id})
    )
    e2e_recorder.expect(
        "runtime stays ready after revocation",
        (runtime_status["is_ready"], runtime_status["binding_status"]),
        (True, "ACTIVE"),
    )

    # ---------- R1C5 (Part 2): Re-grant, Write, and Self-Exit (/leave) ----------
    _release_lock(sim_api, locator)
    checked(
        sim_api.request(
            "POST",
            C + "/add",
            body={**locator, "user_id": editor_id, "role": "admin"},
        )
    )
    _release_lock(sim_api, locator)
    reacquired = checked(editor.request("POST", C + "/lock/acquire", body=locator))
    e2e_recorder.expect("editor reacquired edit lock", reacquired["acquired"], True)

    marker_2 = unique_marker()
    w2_status, w2_payload = _identity_write(
        editor, soul_path, marker_2, actor_id=editor_id
    )
    e2e_recorder.expect("re-granted editor write", w2_status, 200)
    e2e_recorder.expect("re-granted editor write success", w2_payload["success"], True)
    _, own_read_2 = _identity_read(sim_api, soul_path, actor_id=sim_api.staff_id)
    e2e_recorder.expect("owner reads second marker", own_read_2["content"], marker_2)

    left = checked(editor.request("POST", C + "/leave", body=locator))
    e2e_recorder.expect("collaborator left cleanly", left["deleted"], True)
    e2e_recorder.expect(
        "collaborator list empty after leave",
        checked(sim_api.request("GET", C + "/list", query=locator))["collaborators"],
        [],
    )
    editor_bots_left = checked(
        editor.request("GET", "/api/bots/by-owner-or-collaborator")
    )["items"]
    e2e_recorder.expect(
        "bot absent after collaborator leave",
        bot_id in [row["bot_id"] for row in editor_bots_left],
        False,
    )

    leave_put_status, leave_put_payload = _identity_write(
        editor, soul_path, "post-leave-overwrite-" + marker_2, actor_id=editor_id
    )
    e2e_recorder.expect("post-leave write rejected", leave_put_status, 403)
    e2e_recorder.expect(
        "post-leave write no content", "content" in leave_put_payload, False
    )
    leave_get_status, leave_get_payload = _identity_read(
        editor, soul_path, actor_id=editor_id
    )
    e2e_recorder.expect("post-leave read rejected", leave_get_status, 403)
    e2e_recorder.expect(
        "post-leave read no content", "content" in leave_get_payload, False
    )

    _, final_read = _identity_read(sim_api, soul_path, actor_id=sim_api.staff_id)
    e2e_recorder.expect(
        "post-leave writes preserve SOUL.md bytes", final_read["content"], marker_2
    )
    final_status = checked(
        legacy_api("GET", status_path, query={"owner_id": sim_api.staff_id})
    )
    e2e_recorder.expect(
        "runtime stays ready after leave",
        (final_status["is_ready"], final_status["binding_status"]),
        (True, "ACTIVE"),
    )
