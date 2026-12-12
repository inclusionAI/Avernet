"""The deployment's managed CLI block controls market visibility."""

import pytest

from agentclaw.community.di.modules import config_module
from agentclaw.community.di.modules.config_module import ConfigModule


@pytest.mark.parametrize(
    ("user_config", "enabled"),
    [
        ({}, True),
        ({"managed_cli": {"enabled": True}}, True),
        ({"managed_cli": {"enabled": False}}, False),
    ],
)
def test_managed_cli_visibility_from_deployment_config(monkeypatch, user_config, enabled):
    monkeypatch.setattr(config_module, "_user_config", lambda: user_config)
    assert ConfigModule().managed_cli().model_dump() == {"enabled": enabled}
