"""Local fixtures for dispatcher unit tests."""

import pytest

from secbaas.community.core.service.bot_runtime.dispatcher import _wss_dispatcher


@pytest.fixture(autouse=True)
def _legacy_targeted_wss_env(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Match the legacy targeted WSS fixtures' environment regardless of the host."""
    if (
        request.module.__name__.rsplit(".", 1)[-1] == "test_bot_wss_dispatcher"
        and request.cls is not None
        and request.cls.__name__ == "TestDispatchBotWsConnInfoWithDeviceUuid"
    ):
        monkeypatch.setattr(_wss_dispatcher, "get_current_env", lambda: "prod")
