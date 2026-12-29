"""Composition root for the login lookup the admin registration route uses.

``POST /admin/apps`` records who registered an application, so it resolves the
caller through the configured :class:`AuthPlugin`. The one decision made here is
whether that plugin may be trusted to name a caller at all.

:class:`StubAuthPlugin` answers every request with the same hardcoded user and
checks no credential. That is what keeps a local or single-box gateway usable
without an identity backend, and it is exactly what must not happen anywhere
else: ``plugins.auth`` defaults to ``stub``, so a deployment that never
configured a real plugin would otherwise accept every anonymous caller under one
shared name. The stub is therefore handed out only where ``SERVER_ENV`` names a
local environment, and withheld (``None``) everywhere else — including when
``SERVER_ENV`` is unset or unrecognised, so a missing value fails closed.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from gateway.community.plugins.auth.stub import StubAuthPlugin
from gateway.community.spi.auth import AuthPlugin

# The same environments the dev login page and the ``dev_cookie`` strategy are
# confined to (``adapters/web/dev_login.py``).
STUB_LOGIN_ENVS = frozenset({"local", "dev", "test"})


def stub_login_allowed() -> bool:
    """Whether ``SERVER_ENV`` names an environment the stub login may serve."""
    return os.getenv("SERVER_ENV", "").strip().lower() in STUB_LOGIN_ENVS


def build_login_plugin_provider(
    plugin: AuthPlugin,
) -> Callable[[], AuthPlugin | None]:
    """A callable answering, per request, which plugin may resolve the caller.

    A real plugin is always returned as is. The stub is returned only while
    ``SERVER_ENV`` names a local environment; otherwise the answer is ``None``
    and the caller refuses the request instead of recording an identity nobody
    presented. ``SERVER_ENV`` is read on each call, as the dev login page does,
    so the decision cannot be frozen at a value the process no longer has.
    """
    is_stub = isinstance(plugin, StubAuthPlugin)

    def _provide() -> AuthPlugin | None:
        if is_stub and not stub_login_allowed():
            return None
        return plugin

    return _provide
