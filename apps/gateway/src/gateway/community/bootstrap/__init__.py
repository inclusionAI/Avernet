"""Bootstrap — dependency injection and application lifecycle.

The composition root: wires concrete plugins and services into the app. Adapters
import the built objects from here (e.g. the ``Authenticator``) rather than
constructing plugins themselves.

``bootstrap_app()`` is the single entry point: it initialises the container,
resolves all plugins, builds the auth + forwarding subsystems, and returns
everything the adapter needs — no individual plugin resolution in app.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from dependency_injector.wiring import Provide

from gateway.community.core.access_key import AccessKeyIssuer
from gateway.community.core.app import AppRegistrar
from gateway.community.core.authn import Authenticator
from gateway.community.core.baas_migration import BaasKeyMigrator
from gateway.community.core.forwarding import Forwarding
from gateway.community.core.rate_limiting import AdmissionController
from gateway.community.spi.auth import AuthPlugin
from gateway.community.spi.principal_signer import PrincipalSigner

from ._authn import build_authenticator
from ._configs import DatabaseConfig, init_container_config, load_container_config
from ._container import (
    ApplicationContainer,
    initialize_services,
    shutdown_services,
)
from ._credential_issuance import (
    build_access_key_issuer,
    build_app_registrar,
    build_baas_key_migrator,
)
from ._database import initialize_database
from ._forwarding import build_forwarding
from ._login import build_login_plugin_provider
from ._principal_signer import build_principal_signer
from ._rate_limiting import build_admission

_container: ApplicationContainer | None = None


@dataclass(frozen=True)
class BootstrapResult:
    authenticator: Authenticator
    forwarding: Forwarding
    principal_signer: PrincipalSigner
    access_key_issuer: AccessKeyIssuer
    app_registrar: AppRegistrar
    baas_key_migrator: BaasKeyMigrator
    #: Present only when rate limiting is enabled; ``None`` leaves the forward
    #: path untouched (no admission step), preserving existing behaviour.
    admission: AdmissionController | None
    #: Answers, per request, the ``AuthPlugin`` to resolve a login user with —
    #: or ``None`` when the configured plugin must not name callers in this
    #: environment (the stub outside local/dev/test). See ``_login.py``.
    login_plugin_provider: Callable[[], AuthPlugin | None]

    _container: ApplicationContainer = field(repr=False)

    def served_openapi(
        self,
        *,
        title: str,
        version: str,
        description: str = "",
    ) -> dict[str, object]:
        """Return the served OpenAPI document across all configured domains."""
        return self.forwarding.served_openapi(
            self.authenticator.route_security,
            title=title,
            version=version,
            description=description,
        )

    def served_internal_openapi(
        self,
        *,
        title: str,
        version: str,
        description: str = "",
    ) -> dict[str, object]:
        """Return the served OpenAPI document for configured internal APIs."""
        return self.forwarding.served_internal_openapi(
            title=title,
            version=version,
            description=description,
        )

    def shutdown(self) -> None:
        import asyncio

        plugins = self._container.plugins()

        def _run_close(coro_fn) -> None:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(coro_fn())
                else:
                    loop.run_until_complete(coro_fn())
            except RuntimeError:
                pass

        db = plugins.database()
        if hasattr(db, "close"):
            _run_close(db.close)

        # Release the rate-limiter's backend client (async close) if one is wired.
        limiter = plugins.rate_limiter()
        if limiter is not None and hasattr(limiter, "close"):
            _run_close(limiter.close)

        shutdown_services(self._container)


def bootstrap_app() -> BootstrapResult:
    """Initialise the DI container, resolve plugins, build auth + forwarding.

    This is the single entry point for the adapter layer. ``app.py`` calls
    this once and receives ready-made objects — no individual plugin
    resolution, no builder function calls, no container internals exposed.
    """
    container = get_container()
    init_container_config(container)
    initialize_services(container)

    authenticator = container.authenticator()
    forwarding = container.forwarding()
    principal_signer = build_principal_signer(
        user_config=container.user_config(),
        secret_resolver=container.plugins().secret_resolver(),
    )
    db = container.plugins().database()
    access_key_issuer = build_access_key_issuer(db, principal_signer)
    app_registrar = build_app_registrar(db)
    baas_key_migrator = build_baas_key_migrator(db)
    admission = build_admission(
        user_config=container.user_config(),
        limiter=container.plugins().rate_limiter(),
    )
    return BootstrapResult(
        authenticator=authenticator,
        forwarding=forwarding,
        principal_signer=principal_signer,
        access_key_issuer=access_key_issuer,
        app_registrar=app_registrar,
        baas_key_migrator=baas_key_migrator,
        admission=admission,
        login_plugin_provider=build_login_plugin_provider(container.plugins().auth()),
        _container=container,
    )


def get_container() -> ApplicationContainer:
    global _container
    if _container is None:
        _container = ApplicationContainer()
        from ._container import _inject_enterprise_plugins

        _inject_enterprise_plugins(_container)
    return _container


def set_container(container: ApplicationContainer) -> None:
    global _container
    from ._container import _inject_enterprise_plugins

    _inject_enterprise_plugins(container)
    _container = container


__all__ = [
    "ApplicationContainer",
    "Authenticator",
    "BaasKeyMigrator",
    "BootstrapResult",
    "DatabaseConfig",
    "Forwarding",
    "Provide",
    "bootstrap_app",
    "build_access_key_issuer",
    "build_admission",
    "build_app_registrar",
    "build_authenticator",
    "build_baas_key_migrator",
    "build_forwarding",
    "build_principal_signer",
    "initialize_database",
    "get_container",
    "init_container_config",
    "initialize_services",
    "load_container_config",
    "set_container",
    "shutdown_services",
]
