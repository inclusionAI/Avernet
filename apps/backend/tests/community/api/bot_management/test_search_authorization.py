"""Search filter identities must never grant configuration access."""
import pytest
from tests.community.api.bot_management._bot_router_test_support import (  # noqa: F401
    client, mock_bot_service, mock_passport,
)


def test_foreign_collaborator_is_rejected_before_search(client):
    tc, svc, _ = client
    svc.search_bots.return_value = {"total": 1, "items": [{
        "bot_id": "private", "owner_id": "victim", "user_role": "admin",
        "ext": {"envs": {"GIT_TOKEN": "synthetic-secret"}},
    }]}
    body = tc.post("/api/bots/search", json={
        "owner_id": "victim", "collaborator_user_id": "victim-manager",
    }).json()
    assert body["success"] is False
    assert body["error_code"] == 403
    assert body["data"] is None
    svc.search_bots.assert_not_called()


@pytest.mark.parametrize("role", [None, "admin", "member"])
def test_unbound_role_never_exposes_configuration(client, role):
    tc, svc, _ = client
    svc.search_bots.return_value = {"total": 1, "items": [{
        "bot_id": "other", "owner_id": "victim", "user_role": role,
        "ext": {"envs": {"GIT_TOKEN": "synthetic-secret"}},
        "publish": {"ext": {"envs": {
            "OSS_ACCESS_KEY_ID": "synthetic-key",
            "OSS_ACCESS_KEY_SECRET": "synthetic-secret",
        }}},
        "template_config": {"envs": {"TOKEN": "synthetic-token"}},
        "bot_template_config": {"envs": {"TOKEN": "synthetic-token"}},
    }]}
    body = tc.post("/api/bots/search", json={"owner_id": "victim"}).json()
    assert body["success"] is True
    item = body["data"]["items"][0]
    assert item["bot_id"] == "other"
    assert not {"ext", "publish", "template_config", "bot_template_config"} & item.keys()
    assert item.get("user_role") is None


@pytest.mark.parametrize(("owner", "collaborator", "role"), [
    ("test_user", None, None), ("victim", "test_user", "admin"),
    ("victim", "test_user", "member"),
])
def test_authenticated_management_access(client, owner, collaborator, role):
    tc, svc, _ = client
    svc.search_bots.return_value = {"total": 1, "items": [{
        "bot_id": "managed", "owner_id": owner, "user_role": role,
        "ext": {"configuration": "managed"},
    }]}
    body = tc.post("/api/bots/search", json={"collaborator_user_id": collaborator}).json()
    assert body["success"] is True
    assert body["data"]["items"][0]["ext"] == {"configuration": "managed"}
