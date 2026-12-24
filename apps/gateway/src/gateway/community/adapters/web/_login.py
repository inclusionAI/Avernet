"""Delivery-layer login dependency for routes that record who called them.

``require_login_display_name`` resolves the caller through the ``AuthPlugin``
the composition root placed on ``app.state`` and returns the name to store. It
answers in the standard envelope, and every refusal happens before the route
body runs, so a refused request writes nothing:

==========================================  ======  ==========
outcome                                     status  code
==========================================  ======  ==========
plugin raised ``AuthError`` (no login)      401     ``401001``
plugin returned a blank ``display_name``    403     ``403001``
plugin raised anything else (lookup fault)  503     ``503001``
no usable plugin in this environment        503     ``503002``
==========================================  ======  ==========

The split between 401 and 503 is the ``AuthPlugin`` contract itself:
``AuthError`` means the caller has no valid login, and any other exception
means the lookup could not be completed (``spi/auth/_protocols.py``).

Only ``display_name`` is ever returned. A user without one is refused rather
than recorded under ``id`` or ``username``: the stored value is a human-facing
name, and silently substituting an account id is the inconsistency this
dependency exists to remove.
"""

from __future__ import annotations

from fastapi import Request

from gateway.community.adapters.web._envelope import GatewayError
from gateway.community.logger import get_logger
from gateway.community.spi.auth import AuthError

logger = get_logger("login")


async def require_login_display_name(request: Request) -> str:
    """FastAPI dependency: the logged-in caller's display name, or a refusal."""
    plugin = request.app.state.login_plugin_provider()
    if plugin is None:
        # Decided by the composition root (``bootstrap/_login.py``). The
        # message names the rule, not this deployment's configuration.
        logger.warning(
            "no usable login provider on %s: plugins.auth selects the stub "
            "outside SERVER_ENV local/dev/test",
            request.url.path,
        )
        raise GatewayError(
            503,
            2,
            "no login provider is available: the stub login is accepted only "
            "when SERVER_ENV is local, dev or test",
        )
    try:
        user = await plugin.get_login_user(
            cookie=request.headers.get("cookie"),
            referer=request.headers.get("referer"),
        )
    except AuthError as err:
        # The plugin's wording may describe its backend; the caller needs only
        # to know that they must log in.
        logger.info("login required on %s: %s", request.url.path, err)
        raise GatewayError(401, 1, "login required") from err
    except Exception as err:
        # The cause goes to the log with its traceback and never to the body.
        logger.exception("login lookup failed on %s", request.url.path)
        raise GatewayError(503, 1, "login lookup failed") from err

    display_name = (user.display_name or "").strip()
    if not display_name:
        logger.warning(
            "login user has no display name on %s; refusing", request.url.path
        )
        raise GatewayError(403, 1, "login user has no display name")
    return display_name
