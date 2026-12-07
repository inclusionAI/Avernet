"""The deployment's managed CLI block controls market visibility."""

import pytest

from agentclaw.community.di.modules import config_module
from agentclaw.community.di.modules.config_module import ConfigModule


@pytest.mark.parametrize(
    ("user_config", "user_id", "visible"),
    [
        ({}, None, True),
        ({"managed_cli": {"enabled": False}}, "user-1", False),
        ({"managed_cli": {"enabled": False, "user_whitelist": ["user-1"]}}, "user-1", True),
        ({"managed_cli": {"enabled": False, "user_whitelist": ["user-1"]}}, None, False),
        ({"managed_cli": {"enabled": False, "user_whitelist": [""]}}, "", False),
    ],
)
def test_managed_cli_visibility_from_deployment_config(monkeypatch, user_config, user_id, visible):
    monkeypatch.setattr(config_module, "_user_config", lambda: user_config)
    assert ConfigModule().managed_cli().is_managed_cli_visible(user_id) is visible
