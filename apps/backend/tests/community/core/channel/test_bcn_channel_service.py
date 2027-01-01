"""User-authenticated legacy BCN binding compatibility, without network."""

from types import SimpleNamespace

import httpx
import pytest

from agentclaw.community.core.channel.services.bcn_channel_service import (
    BcnChannelService,
)
from agentclaw.community.core.channel.errors import (
    ChannelBindingConflictError,
    ChannelNotFoundError,
    ChannelSyncError,
)


def binding(binding_id="binding-1", target="bot:entity"):
    return {
        "id": binding_id,
        "channel_type": "dingtalk",
        "account_ref": "robot",
        "target": {"bot": {"bot_id": target}},
        "env": "pre",
        "status": "active",
        "config": {
            "robot_code": "robot",
            "client_id": "app",
            "client_secret": "dummy",
            "forward_sender_identity": True,
            "final_display": "final_only",
            "send_mode": {
                "mode": "normal",
                "message_type": "markdown",
                "private": "hidden",
            },
        },
    }


class Http:
    def __init__(self):
        self.calls = []
        self.rows = {"bot:entity": [binding()], "bot": [binding("new", "bot")]}
        self.fail = False

    def get(self, path, **kwargs):
        self.calls.append(("get", path, kwargs))
        return httpx.Response(
            503 if self.fail else 200,
            json={"items": self.rows[kwargs["params"]["target_id"]]},
        )

    def post(self, path, **kwargs):
        self.calls.append(("post", path, kwargs))
        return httpx.Response(200, json=binding())

    def delete(self, path, **kwargs):
        self.calls.append(("delete", path, kwargs))
        return httpx.Response(200, json={"ok": True})


class Channels:
    def __init__(self):
        self.rows, self.deleted = [], []
        self.fail_delete = False

    def list_channels(self, **kwargs):
        return self.rows

    def delete(self, channel_id):
        if self.fail_delete:
            raise RuntimeError("database unavailable")
        self.deleted.append(channel_id)


def setup():
    http, channels = Http(), Channels()
    channels.rows = [
        SimpleNamespace(
            id=9,
            config={"binding_mode": "bcn_gateway", "bcs_binding_id": "new"},
            identity_id="entity",
            bind_bot_id="bot",
            deleted=0,
            stage="draft",
            env="pre",
            gmt_create=None,
        )
    ]
    bots = SimpleNamespace(
        get_bot_by_address=lambda bot, owner: {"entity_id": "entity", "owner_id": owner}
    )
    return (
        BcnChannelService(
            http, bots, channels, "https://example.test/channels/dingtalk/callback"
        ),
        http,
        channels,
    )


def test_reads_legacy_and_bare_targets_and_forwards_only_caller_auth():
    service, http, _ = setup()
    headers = {
        "Cookie": "fixture-session",
        "Authorization": "fixture-identity",
        "X-Trace-ID": "trace",
        "Host": "untrusted",
    }
    result = service.list_bindings("bot", "owner", headers)
    assert result.target_id == "bot:entity"
    assert [row.id for row in result.items] == ["binding-1", "new"]
    assert result.items[0].created_at is None
    assert result.items[0].config["final_display"] == "final_only"
    assert "client_secret" not in result.items[0].config
    assert "private" not in result.items[0].config["send_mode"]
    assert all(
        call[2]["headers"] == {k: v for k, v in headers.items() if k != "Host"}
        for call in http.calls
    )
    assert result.callback_url.endswith("/channels/dingtalk/callback")


def test_deduplicates_only_by_binding_id():
    service, http, _ = setup()
    http.rows["bot:entity"][0]["id"] = "new"
    http.rows["bot"] = [binding("new")]
    assert len(service.list_bindings("bot", "owner", {}).items) == 1


def test_bare_target_requires_a_scoped_backend_binding_link():
    service, http, channels = setup()
    http.rows["bot"].append(binding("foreign-bare", "bot"))
    result = service.list_bindings("bot", "owner", {})
    assert "foreign-bare" not in {row.id for row in result.items}
    channels.rows = []
    http.calls.clear()
    service.list_bindings("bot", "owner", {})
    assert [call[2]["params"]["target_id"] for call in http.calls] == ["bot:entity"]


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"code":"conflict","params":{"conflicting_target":{"type":"user","id":"x"}}}',
        b'{"code":"conflict","params":{"conflicting_target":{"type":"bot","id":" "}}}',
        b'{"code":"conflict","params":{"conflicting_target":{"type":"bot","id":"x","name":{}}}}',
    ],
)
def test_malformed_conflict_remains_a_conflict_without_details(body):
    service, http, _ = setup()
    http.post = lambda *args, **kwargs: httpx.Response(409, content=body)
    with pytest.raises(ChannelBindingConflictError) as error:
        service.create_binding("bot", "owner", {"robot_code": "robot"}, {})
    assert error.value.target is None
    assert not http.calls  # No fallback enumeration of other Bots or Groups.


def test_query_failure_is_not_an_empty_success():
    service, http, _ = setup()
    http.fail = True
    with pytest.raises(ChannelSyncError):
        service.list_bindings("bot", "owner", {})


def test_rejects_foreign_binding_and_never_deletes_it():
    service, http, channels = setup()
    with pytest.raises(ChannelNotFoundError):
        service.delete_binding("bot", "owner", "foreign", {})
    assert not channels.deleted
    assert all(call[0] != "delete" for call in http.calls)
    http.rows["bot:entity"] = [binding(target="another:owner")]
    with pytest.raises(ChannelSyncError):
        service.list_bindings("bot", "owner", {})


def test_create_matches_legacy_account_target_and_options_without_env():
    service, http, _ = setup()
    config = {
        "robot_code": "robot",
        "client_id": "app",
        "client_secret": "dummy",
        "forward_sender_identity": True,
        "final_display": "final_only",
        "send_mode": {
            "mode": "streaming_card",
            "card_template_id": "card",
            "fallback_message_type": "markdown",
        },
    }
    result = service.create_binding("bot", "owner", config, {"Cookie": "fixture"})
    body = http.calls[0][2]["json"]
    assert body["account_ref"] == "robot"
    assert body["target"] == {"bot": {"bot_id": "bot:entity"}}
    assert body["config"] == config
    assert body["group_chat_scope"] == "per_sender"
    assert "env" not in body
    assert "client_secret" not in result.config


def test_managed_delete_cleans_local_row_and_retries_partial_db_failure():
    service, http, channels = setup()
    channels.rows = [
        SimpleNamespace(
            id=7,
            config={"binding_mode": "bcn_gateway", "bcs_binding_id": "binding-1"},
            identity_id="entity",
            bind_bot_id="bot",
            deleted=0,
            stage="draft",
            env="pre",
            gmt_create=None,
        )
    ]
    channels.fail_delete = True
    with pytest.raises(RuntimeError, match="database"):
        service.delete_binding("bot", "owner", "binding-1", {})
    http.rows["bot:entity"] = []
    channels.fail_delete = False
    service.delete_binding("bot", "owner", "binding-1", {})
    assert channels.deleted == [7]


def test_unbound_backend_configuration_stays_visible_and_deletes_locally():
    service, http, channels = setup()
    channels.rows = [
        SimpleNamespace(
            id=8,
            config={"binding_mode": "bcn_gateway", "client_secret": "dummy"},
            identity_id="entity",
            bind_bot_id="bot",
            deleted=0,
            stage="draft",
            env="pre",
            gmt_create=None,
        )
    ]
    listing = service.list_bindings("bot", "owner", {})
    item = next(row for row in listing.items if row.id == "backend-row:8")
    assert item.status == "unbound"
    assert "client_secret" not in item.config
    service.delete_binding("bot", "owner", item.id, {})
    assert channels.deleted == [8]
    assert not any(call[0] == "delete" for call in http.calls)


def test_default_bot_never_reads_unattributable_bare_default_bindings():
    service, http, _ = setup()
    http.rows = {
        "default:entity": [binding(target="default:entity")],
        "default": [binding("foreign", "default")],
    }
    result = service.list_bindings("default", "owner", {})
    assert [item.id for item in result.items] == ["binding-1"]
    assert [call[2]["params"]["target_id"] for call in http.calls] == ["default:entity"]
