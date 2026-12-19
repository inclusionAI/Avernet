"""Legacy Bot envelopes carry stable references without touching configuration."""

from copy import deepcopy

import pytest

from agentclaw.community.adapters.http.bot_management.schemas import ApiResponse
from tests.community.api.bot_management import _bot_router_test_support as router_support

client = router_support.client
mock_bot_service = router_support.mock_bot_service
mock_passport = router_support.mock_passport


@pytest.mark.parametrize("slot", ["detail", "items", "bot"])
@pytest.mark.parametrize("owner", ["old", "new", "third"])
def test_legacy_response_retains_personnel_and_stable_address(slot, owner):
    bot = {
        "bot_id": "bot",
        "bot_type": "personal",
        "entity_id": "original",
        "owner_id": owner,
    }
    data = bot if slot == "detail" else {slot: [bot] if slot == "items" else bot}
    original = deepcopy(data)
    response = ApiResponse(success=True, data=data)
    projected = response.data if slot == "detail" else response.data[slot]
    if slot == "items":
        projected = projected[0]
    assert projected["bcn_bot_id"] == "bot:original"
    assert projected["owner_id"] == owner
    assert data == original
    assert response.model_dump()["data"] == response.data


def test_only_bot_envelope_slots_are_projected():
    value = {
        "bot_id": "embedded",
        "entity_id": "e",
        "owner_id": "o",
        "bot_type": "personal",
    }
    response = ApiResponse(
        success=True,
        data={
            "ext": value,
            "template_config": value,
            "items": ["not-a-bot", {"bot_id": "partial"}],
        },
    )
    assert response.data == {
        "ext": value,
        "template_config": value,
        "items": ["not-a-bot", {"bot_id": "partial"}],
    }


def test_legacy_http_list_projects_stable_reference(client):
    tc, svc, _ = client
    svc.list_bots.return_value = {
        "total": 1,
        "items": [
            {
                "bot_id": "bot",
                "bot_type": "personal",
                "entity_id": "original",
                "owner_id": "new",
            }
        ],
    }
    response = tc.get("/api/bots")
    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["bcn_bot_id"] == "bot:original"


def test_public_search_keeps_reference_without_exposing_private_config(client):
    tc, svc, _ = client
    svc.search_bots.return_value = {
        "total": 1,
        "items": [
            {
                "bot_id": "bot",
                "bot_type": "personal",
                "entity_id": "original",
                "owner_id": "other",
                "ext": {"private": "value"},
            }
        ],
    }
    response = tc.post("/api/bots/search", json={})
    assert response.status_code == 200
    bot = response.json()["data"]["items"][0]
    assert bot["bcn_bot_id"] == "bot:original"
    assert "ext" not in bot
