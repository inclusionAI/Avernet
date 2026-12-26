"""StubAuthPlugin — test double for AuthPlugin.

Returns a hardcoded user and always-allowed permissions so the
open-source edition runs without an identity backend.

It checks no credential, so it authenticates nobody. Routes that record the
login user receive it only where ``SERVER_ENV`` is local, dev or test — see
``bootstrap/_login.py``.
"""

from __future__ import annotations

from gateway.community.spi.auth import AuthenticatedUser, AuthPlugin


class StubAuthPlugin(AuthPlugin):
    """Stub implementation of AuthPlugin for bare mode.

    Returns a hardcoded user and always-allowed permissions.
    """

    def __init__(
        self,
        default_user: AuthenticatedUser | None = None,
    ) -> None:
        self._default_user = default_user or AuthenticatedUser(
            id="bare-user-001",
            username="bare_operator",
            display_name="Bare User",
        )

    async def get_login_user(
        self, cookie: str | None = None, referer: str | None = None
    ) -> AuthenticatedUser:
        return self._default_user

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
