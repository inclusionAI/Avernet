from __future__ import annotations

import pytest

from agno_undercover_player.config import Settings, load_settings


def test_configuration_does_not_expose_keys():
    settings = Settings(google_api_key="sensitive-test-value")
    assert "sensitive-test-value" not in repr(settings)
    with pytest.raises(ValueError):
        Settings(google_api_key="x", bcs_ws_url="ws://u:p@a.test/ws/bot")


def test_load_settings_requires_google_api_key(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GOOGLE_API_KEY"):
        load_settings()
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("PLAYER_MODEL", "gemini-test")
    settings = load_settings()
    assert settings.model == "gemini-test"
    assert settings.bcs_ws_url == "ws://127.0.0.1:21000/ws/bot"
