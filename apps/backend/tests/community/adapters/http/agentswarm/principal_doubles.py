"""Shared doubles for the agentswarm adapter tests.

The router authenticates through the public surface's ``require_principal``
(not through the SSO ``AuthPlugin``), so the tests inject a verified caller by
overriding that dependency rather than binding an ``AuthPlugin``. Overriding is
what a bare ``FastAPI()`` fixture can do without standing up the principal
verifier, its middleware and its signing key — none of which these tests are
about.
"""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import HTTPConnection

from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    require_principal,
)
from agentclaw.community.core.gateway_principal.models import (
    GatewayUser,
    UserPrincipal,
)
from agentclaw.community.core.gateway_principal.verifier import VerifiedCaller

DEFAULT_TEST_USER_ID = "staff-1"


def verified_caller(
    user_id: str = DEFAULT_TEST_USER_ID,
    *,
    display_name: str | None = None,
) -> VerifiedCaller:
    """A verified caller naming one end user, the shape the router reads.

    Mirrors what the gateway forwards for a first-party user: a single
    ``user`` principal and no tenant — a user credential asserts none, which
    is why ``tenant`` stays an explicit request parameter on this surface.
    """
    return VerifiedCaller(
        principals=(
            UserPrincipal(
                subject=GatewayUser(
                    id=user_id,
                    username=user_id,
                    display_name=display_name,
                ),
            ),
        ),
    )


class RejectingCaller:
    """A ``require_principal`` replacement that refuses, as the real one does.

    Raises the same error the real dependency raises for a connection it
    cannot trust, so a fixture using it exercises the 401 path without a
    signed token.
    """

    def __call__(self) -> VerifiedCaller:
        from agentclaw.community.adapters.http.openapi_v1.errors import (
            MissingPrincipalError,
        )

        raise MissingPrincipalError("no authenticated caller")


def principal_from_user_id_header(connection: HTTPConnection) -> VerifiedCaller:
    """Resolve the caller from ``x-user-id``, as the local profile does.

    For batteries that drive identity per request (a different owner in each
    case) over the composed app: it stands in for the signed principal the
    gateway would forward, so a case keeps choosing who it acts as.
    """
    from agentclaw.community.adapters.http.openapi_v1.errors import (
        MissingPrincipalError,
    )

    user_id = (connection.headers.get("x-user-id") or "").strip()
    if not user_id:
        raise MissingPrincipalError("no authenticated caller")
    return verified_caller(user_id)


SIGNING_KEY = "agentswarm-endpoint-test-key"


class _FixedSecret:
    """The secret shape ``resolve_signing_key`` reads (``secret_value``)."""

    secret_user = "test"
    secret_value = SIGNING_KEY


class _FixedResolver:
    def get_secret(self, _name: str) -> _FixedSecret:
        return _FixedSecret()


def principal_header(user_id: str) -> dict[str, str]:
    """A signed ``X-Avernet-Principal`` for ``user_id``, as the gateway mints it.

    For endpoint cases that must reach the real verifier (they carry their own
    seeded key) rather than a replaced dependency. Pair it with
    :func:`install_verifier_key` in the case seed.
    """
    import time

    import jwt

    from agentclaw.community.utils import gateway_principal_config as gpc

    now = int(time.time())
    token = jwt.encode(
        {
            "iss": gpc._ISSUER,
            "aud": gpc._AUDIENCE,
            "iat": now,
            "exp": now + 3600,
            "principals": [
                {
                    "type": "user",
                    "subject": {"id": user_id, "username": user_id},
                },
            ],
        },
        SIGNING_KEY,
        algorithm="HS256",
    )
    return {"X-Avernet-Principal": token}


def install_verifier_key() -> None:
    """Point the process-wide principal verifier at :data:`SIGNING_KEY`."""
    from agentclaw.community.utils.gateway_principal_config import (
        init_principal_verifier_config,
    )

    init_principal_verifier_config(_FixedResolver(), "test-key", strict=False)


def attach_caller(
    app: FastAPI,
    caller: VerifiedCaller | None = None,
    *,
    user_id: str = DEFAULT_TEST_USER_ID,
) -> FastAPI:
    """Make ``app`` resolve ``require_principal`` to a fixed verified caller.

    ``caller=None`` resolves to :func:`verified_caller` for ``user_id``. Pass
    :class:`RejectingCaller` to drive the refusal path.
    """
    if isinstance(caller, RejectingCaller):
        app.dependency_overrides[require_principal] = caller
        return app
    resolved = verified_caller(user_id) if caller is None else caller
    app.dependency_overrides[require_principal] = lambda: resolved
    return app
