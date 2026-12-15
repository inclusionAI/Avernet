"""Workspace selection for legacy resource rows."""

from unittest.mock import Mock

import pytest

from agentclaw.community.core.resources.services.resource_service import ResourceService


@pytest.mark.parametrize(
    "metadata, bot, expected",
    [
        ({"entity_id": "upload"}, {"entity_id": "team"}, "upload"),
        (None, {"entity_id": "team", "owner_id": "owner"}, "team"),
        ({}, {"owner_id": "owner"}, "owner"),
        (None, None, "creator"),
        (None, {}, None),
    ],
)
def test_non_default_workspace_precedence(tmp_path, metadata, bot, expected):
    repo = Mock()
    repo.get_by_id.return_value = {
        "name": "Guide",
        "resource_type": "url",
        "bolt_id": "bot",
        "user_id": "creator",
        "metadata": metadata,
    }
    bots = Mock()
    bots.get_by_id.return_value = bot
    for entity in ("upload", "team", "owner", "creator"):
        service = ResourceService(
            repository=repo,
            path_factory=Mock(),
            data_dir=tmp_path,
            bot_repo=bots,
            bot_id="bot",
            entity_id=entity,
        )
        assert (service.get_resource("1") is not None) == (entity == expected)
    if metadata:
        bots.get_by_id.assert_not_called()
    else:
        bots.get_by_id.assert_called_with("bot")
