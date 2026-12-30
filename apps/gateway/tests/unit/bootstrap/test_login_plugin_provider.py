"""The stub login names a caller only in a local environment.

``plugins.auth`` defaults to ``stub``, which authenticates nobody. The provider
built by the composition root hands it out only where ``SERVER_ENV`` is local,
dev or test, and fails closed for every other value — including none at all.
"""

from __future__ import annotations

import pytest

from gateway.community.bootstrap._login import build_login_plugin_provider
from gateway.community.plugins.auth.stub import StubAuthPlugin
from gateway.community.spi.auth import AuthenticatedUser


class _RealPlugin:
    async def get_login_user(
        self, cookie: str | None = None, referer: str | None = None
    ) -> AuthenticatedUser:
        return AuthenticatedUser(id="u1", username="op1", display_name="Op One")

    def is_allowed(self, user: AuthenticatedUser) -> bool:
        return True

    def check_permission(
        self,
        user_id: str,
        permission_codes: str,
        request_url: str = "",
        request_map: str = "",
    ) -> bool:
        return True


@pytest.mark.parametrize("env", ["local", "dev", "test", "LOCAL", " Dev "])
def test_stub_is_provided_in_local_environments(
    env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SERVER_ENV", env)
    stub = StubAuthPlugin()

    assert build_login_plugin_provider(stub)() is stub


@pytest.mark.parametrize(
    "env", ["prod", "pre", "prepub", "gray", "production", "localhost", "", "  "]
)
def test_stub_is_withheld_everywhere_else(
    env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SERVER_ENV", env)

    assert build_login_plugin_provider(StubAuthPlugin())() is None


def test_stub_is_withheld_when_server_env_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SERVER_ENV", raising=False)

    assert build_login_plugin_provider(StubAuthPlugin())() is None


def test_a_stub_subclass_is_still_a_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """Renaming the stub by subclassing it does not lift the restriction."""

    class _Renamed(StubAuthPlugin):  # type: ignore[misc]
        pass

    monkeypatch.setenv("SERVER_ENV", "prod")

    assert build_login_plugin_provider(_Renamed())() is None


@pytest.mark.parametrize("env", ["prod", "local", None])
def test_a_real_plugin_is_provided_in_every_environment(
    env: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if env is None:
        monkeypatch.delenv("SERVER_ENV", raising=False)
    else:
        monkeypatch.setenv("SERVER_ENV", env)
    plugin = _RealPlugin()

    assert build_login_plugin_provider(plugin)() is plugin


def test_the_environment_is_read_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = StubAuthPlugin()
    provide = build_login_plugin_provider(stub)

    monkeypatch.setenv("SERVER_ENV", "local")
    assert provide() is stub
    monkeypatch.setenv("SERVER_ENV", "prod")
    assert provide() is None


async def test_the_stub_supplies_the_local_display_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERVER_ENV", "local")
    plugin = build_login_plugin_provider(StubAuthPlugin())()

    assert plugin is not None
    assert (await plugin.get_login_user()).display_name == "Bare User"
