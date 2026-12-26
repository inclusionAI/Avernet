"""Auth plugin Protocol — unified authentication + authorization contract."""

from __future__ import annotations

from typing import Protocol

from ._models import AuthenticatedUser


class AuthPlugin(Protocol):
    """Plugin protocol for authentication and authorization.

    Unifies login, whitelist, and permission checking into a single contract.

    Implementations:
    - StubAuthPlugin: returns hardcoded user, always-allowed for tests.
    - Enterprise plugin: calls the enterprise SSO / identity API for login.
    """

    async def get_login_user(
        self, cookie: str | None = None, referer: str | None = None
    ) -> AuthenticatedUser:
        """Authenticate user and return user profile.

        Args:
            cookie: User cookie from HTTP request.
            referer: Referer header from HTTP request.

        Returns:
            AuthenticatedUser with user profile information.

        Raises:
            AuthError: The caller has no valid login — no credential was
                presented, or the one presented is missing, expired or
                rejected. Callers answer this as HTTP 401.
            Exception: Anything else means the lookup itself could not be
                completed (the identity backend is unreachable, timed out or
                answered unusably). Callers answer this as HTTP 503. An
                implementation MUST NOT report such a failure as ``AuthError``:
                doing so tells a logged-in user to log in again when the fault
                is the backend's.
        """
        ...

    def is_allowed(self, user: AuthenticatedUser) -> bool:
        """Check whether the user is in the operator whitelist.

        Args:
            user: The authenticated AuthenticatedUser to check.

        Returns:
            True if the user's username is in the whitelist.
        """
        ...

    def check_permission(
        self,
        user_id: str,
        permission_codes: str,
        request_url: str = "",
        request_map: str = "",
    ) -> bool:
        """Check whether a user has the specified permissions.

        Args:
            user_id: The user's stable id (``AuthenticatedUser.id``).
            permission_codes: Comma-separated permission codes to check.
            request_url: Optional request URL context.
            request_map: Optional request mapping context.

        Returns:
            True if the user has ALL specified permissions.
        """
        ...
