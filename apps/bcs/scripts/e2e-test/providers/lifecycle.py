"""Provider administration and managed Bot policies via a live isolated BCS."""
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from a2a_server_env import bcs_server, fixture_config

WEBHOOK = "http://127.0.0.1:19491/provider"
REGISTRATION = {
    "name": "Editorial tools", "slug": "editorial", "webhook_url": WEBHOOK,
    "protocol_version": "2.0", "auth": {"mode": "static_bearer"},
}


def invalid_settings():
    for slug in ("Bad slug", "-first", "bad!", "a" * 65):
        yield {"slug": slug}, "slug"
    for field in ("webhook_url", "admin_callback_url"):
        yield {field: "relative/path"}, field
    yield {"protocol_version": "unsupported"}, "protocol_version"
    yield {"collaboration_scope": "invalid"}, "collaboration_scope"
    mapping = {"assign": "bcs_assign_task"}
    for mode, options, reason in (
        ("native_tool", {"mcp_server": "tools"}, "must not set"),
        ("native_tool", {"tool_name_mapping": mapping}, "must not set"),
        ("native_mcp", {}, "requires mcp_server"),
        ("native_mcp", {"mcp_server": "tools", "mcporter_command": "run"}, "must not set"),
        ("mcporter_mcp", {"mcp_server": "tools"}, "requires mcp_server and mcporter_command"),
        ("mcporter_mcp", {"mcp_server": "tools", "mcporter_command": "run",
                          "tool_name_mapping": mapping}, "must not set"),
    ):
        yield {"coordination": {"mode": mode, **options}}, reason
    for tools, reason in (
        ({" assign": "bcs_assign_task"}, "invalid provider tool name"),
        ({"assign": "unknown"}, "unsupported canonical tool"),
        ({str(i): "bcs_assign_task" for i in range(33)}, "32 entries"),
    ):
        yield {"coordination": {"mode": "native_mcp", "mcp_server": "tools",
                                "tool_name_mapping": tools}}, reason


def register(story):
    story.request("POST", "/me/ensure-human", {})
    for fields, reason in invalid_settings():
        error = story.request("POST", "/providers", {**REGISTRATION, **fields}, status=400)
        assert reason in error["error"], (fields, error)
    provider = story.request("POST", "/providers", REGISTRATION)
    pid, admin = provider["provider_id"], provider["provider_admin_token"]
    path = "/providers/" + pid
    other = story.request("POST", "/providers", {**REGISTRATION, "slug": "review"})
    story.request("POST", "/providers", REGISTRATION, status=409)
    story.request("GET", path, status=401)
    other_admin = other["provider_admin_token"]
    story.request("GET", path, token=other_admin, status=403)
    for method, suffix in (("PATCH", ""), ("POST", "/disable"), ("POST", "/enable")):
        error = story.request(method, path + suffix, {}, token=admin, owner=story.foreign, status=403)
        assert error["error"] == "provider_owner_required"

    # An invalid field must not commit any of the other changes in the same request.
    before = story.request("GET", path, token=admin)
    for fields, reason in invalid_settings():
        error = story.request("PATCH", path, {"name": "Rejected", **fields}, token=admin, status=400)
        assert reason in error["error"], (fields, error)
    assert story.request("GET", path, token=admin) == before
    changes = {"slug": "editorial-v2", "name": "Editorial v2", "webhook_url": WEBHOOK + "/v2",
               "admin_callback_url": WEBHOOK + "/admin", "protocol_version": "1.0",
               "coordination": {"mode": "native_mcp", "mcp_server": "tools",
                                "tool_name_mapping": {"assign": "bcs_assign_task"}}}
    updated = story.request("PATCH", path, changes, token=admin)
    for field, value in changes.items():
        assert updated[field] == value, field
    story.request("GET", "/providers/by-slug/editorial", status=404)
    public = story.request("GET", "/providers/by-slug/editorial-v2")
    assert public["provider_id"] == pid and public["enabled"] and public["name"] == changes["name"]
    assert not {"provider_admin_token", "bcs_to_provider_token", "admin_callback_url", "webhook_url"} & public.keys()
    manager = other["provider_id"]
    for invalid, reason in (("unknown", "not found"), ("bad id", "invalid authorized_manager_provider_id")):
        patch = {"organization_management": {"authorized_manager_provider_ids": [manager, invalid]}}
        error = story.request("PATCH", path, patch, token=admin, status=400)
        assert reason in error["error"], reason
    assert story.request("GET", path, token=admin) == updated
    # Ignore self references and duplicate grants, then revoke the remaining grant.
    for ids, expected in (([manager, pid, manager], [manager]), ([], [])):
        patch = {"organization_management": {"authorized_manager_provider_ids": ids}}
        story.request("PATCH", path, patch, token=admin)
        saved = story.request("GET", path, token=admin)
        assert saved["organization_management"]["authorized_manager_provider_ids"] == expected
        assert saved["coordination"] == changes["coordination"]
    return provider, other


def manage_bot(story, provider, other):
    pid, admin = provider["provider_id"], provider["provider_admin_token"]
    path = "/providers/" + pid

    def call(method, suffix, body=None, status=200):
        return story.request(method, path + suffix, body, token=admin, status=status)

    bot = {"name": "Reviewer", "provider_bot_ref": "reviewer", "owners": [story.owner]}
    for fields, reason in (
        ({"owners": []}, "between 1 and 101"), ({"owners": [""]}, "valid raw user ids"),
        ({"owners": [str(i) for i in range(102)]}, "between 1 and 101"),
        ({"provider_bot_ref": "bad ref"}, "provider_bot_ref"), ({"webhook_url": "bad"}, "webhook_url"),
    ):
        error = call("POST", "/bots", {**bot, **fields}, 400)
        assert reason in error["error"], reason
    error = call("POST", "/bots", plugin_bot(story.owner), 400)
    assert "requires an allow-listed provider" in error["error"]
    assert call("GET", "/bots")["items"] == []
    registered = call("POST", "/bots", bot)
    bid = registered["bot_uuid"]
    replay = call("POST", "/bots", bot)
    assert replay["bot_uuid"] == bid
    assert not replay.get("bot_runtime_token")
    assert [row["bot_uuid"] for row in call("GET", "/bots")["items"]] == [bid]
    detail = "/bot-detail?provider_bot_ref=reviewer"
    initial = call("GET", detail)
    assert initial == call("GET", "/bot-detail?bot_uuid=" + bid)
    assert initial["created_by"] == story.owner and initial["provider_bot_ref"] == "reviewer"
    for suffix in ("", "?bot_uuid=", "?bot_uuid=" + bid + "&provider_bot_ref=reviewer"):
        error = call("GET", "/bot-detail" + suffix, status=400)
        assert "exactly one" in error["error"]
    call("GET", "/bot-detail?provider_bot_ref=missing", status=404)
    endpoint = "/bots/reviewer"
    for fields, reason in (
        ({"name": "Ignored", "webhook_url": WEBHOOK}, "separately"),
        ({"visibility": "unknown"}, "visibility"), ({"webhook_url": "bad"}, "webhook_url"),
    ):
        assert reason in call("PATCH", endpoint, fields, 400)["error"]
    assert call("GET", detail) == initial
    changes = {"name": "New reviewer", "summary": "Review drafts", "visibility": "public",
               "domains": ["editorial"], "scopes": ["review"]}
    call("PATCH", endpoint, changes)
    changed = call("GET", detail)
    for field, value in changes.items():
        assert changed[field] == value, field
    for url in (WEBHOOK + "/override", None):
        result = call("PATCH", endpoint, {"webhook_url": url})
        assert result["webhook_url"] == url and result["name"] == changes["name"]

    assert call("POST", "/disable", {})["disabled"]
    assert not story.request("GET", "/providers/by-slug/editorial-v2")["enabled"]
    assert "disabled" in call("GET", "/bots", status=400)["error"]
    assert not call("POST", "/enable", {})["disabled"]
    assert call("GET", detail) == changed
    attributes = f"/bots/{bid}/attributes"
    for method, suffix, body in (("GET", attributes, None), ("PATCH", attributes, {"visibility": "private"}),
                                 ("GET", "/bots/by-task-modes", None),
                                 ("POST", "/delivery/switch-bot", {"bot_id": bid, "provider_bot_ref": "dest"})):
        assert "not allowed" in call(method, suffix, body, 403)["error"]
    other_admin = other["provider_admin_token"]
    story.request("GET", path + "/bots/by-task-modes", token=other_admin, status=403)
    return bid


def check_managed_attributes(story, provider, bid):
    admin = provider["provider_admin_token"]
    root = "/providers/" + provider["provider_id"] + "/bots"

    def call(method, suffix, body=None, status=200):
        return story.request(method, root + suffix, body, token=admin, status=status)

    attr = f"/{bid}/attributes"
    original = call("GET", attr)
    assert original["visibility"] == "public"
    call("GET", "/missing/attributes", status=404)
    for fields, reason in (({}, "at least one field"), ({"unknown": True}, "invalid"),
                           ({"friend_check_in_strategy": "bad"}, "invalid"),
                           ({"visibility": "unknown"}, "visibility")):
        assert reason in call("PATCH", attr, fields, 400)["error"]
    assert call("GET", attr) == original
    updated = {"visibility": "private", "user_visibility": "public", "friend_ext": {"team": "release"},
               "friend_check_in_strategy": "APPROVAL"}
    assert call("PATCH", attr, updated) == updated
    assert call("GET", attr) == updated

    for field in ("status", "user_visibility", "task_claim_mode", "task_dream_mode"):
        error = call("GET", "/by-task-modes?" + field + "=invalid", status=400)
        assert field in error["error"]
    for filters, present in (
        ({}, True), ({"status": " ONLINE "}, True), ({"status": "hidden"}, False),
        ({"visibility": "private"}, True), ({"visibility": "public"}, False),
        ({"user_visibility": "public"}, True), ({"user_visibility": "protected"}, False),
        ({"user_visibility": "private"}, False), ({"task_claim_mode": "false"}, True),
        ({"task_dream_mode": "true"}, False), ({"task_claim_mode": "0", "match_mode": "all"}, True),
        ({"status": " ", "user_visibility": "", "task_dream_mode": ""}, True),
    ):
        rows = call("GET", "/by-task-modes?" + urlencode(filters))["items"]
        assert [row["bot_id"] for row in rows] == ([bid] if present else []), filters
    for deleted in (True, False):
        result = call("DELETE", "/reviewer")
        assert result["deleted"] is deleted and result["bot_uuid"] == bid
    assert not call("DELETE", "/never-registered")["deleted"]


def plugin_bot(owner):
    return {"name": "Addon", "owners": [owner], "provider_bot_ref": "addon:" + owner,
            "connection_mode": "plugin"}


def check_delivery(story, provider, other):
    pid, admin = provider["provider_id"], provider["provider_admin_token"]
    path = "/providers/" + pid
    switch = path + "/delivery/switch-bot"
    plugin = plugin_bot(story.owner)
    ref = plugin["provider_bot_ref"]
    for _ in range(2):
        bot = story.request("POST", path + "/bots", plugin, token=admin)
        assert bot["bot_uuid"] == ref and bot["provider_id"] == pid
    # Plugin registration has a membership but no HTTP delivery binding yet.
    detail = path + "/bot-detail?" + urlencode({"provider_bot_ref": ref})
    profile = story.request("GET", detail, token=admin)
    assert profile["created_by"] == story.owner and profile["name"] == plugin["name"]
    move = {"bot_id": ref, "provider_bot_ref": ref}
    other_admin = other["provider_admin_token"]
    story.request("POST", switch, move, token=other_admin, status=403)
    for fields, reason in (({"bot_id": ""}, "bot_id must not be empty"),
                           ({"provider_bot_ref": " "}, "provider_bot_ref must not be empty"),
                           ({"provider_bot_ref": "bare"}, "must include owner")):
        error = story.request("POST", switch, {**move, **fields}, token=admin, status=400)
        assert reason in error["error"], reason
    story.request("POST", path + "/disable", {}, token=admin)
    error = story.request("POST", switch, move, token=admin, status=409)
    assert "provider disabled" in error["error"]
    story.request("POST", path + "/enable", {}, token=admin)
    for replay in (False, True):
        result = story.request("POST", switch, move, token=admin)
        assert result["success"] and result["data"]["idempotent_replay"] is replay
        assert result["data"]["provider_id"] == pid
        assert result["data"]["bot_id"] == result["data"]["provider_bot_ref"] == ref
        assert not result["data"]["websocket_kicked"]
    assert story.request("GET", detail, token=admin) == profile
    bindings = story.request("GET", path + "/bots", token=admin)
    assert [row["bot_uuid"] for row in bindings["items"] if row["provider_bot_ref"] == ref] == [ref]


def check_lifecycle(binary):
    with tempfile.TemporaryDirectory(prefix="bcs-provider-admin-") as directory:
        root = Path(directory)
        story, config, env = fixture_config(binary, root, "providerowner")
        with bcs_server(binary, story, root, config, env):
            provider, other = register(story)
            bid = manage_bot(story, provider, other)
        # Reopen the same temporary database with just this Provider allowed to manage attributes.
        config["allowed_switch_provider_ids"] = [provider["provider_id"]]
        with bcs_server(binary, story, root, config, env):
            check_managed_attributes(story, provider, bid)
            check_delivery(story, provider, other)
        print(f"Provider lifecycle: {story.checks} HTTP checks passed", flush=True)
