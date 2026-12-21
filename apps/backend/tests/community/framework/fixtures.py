"""Function-scoped pytest fixtures for the endpoint test framework.

``app_with_testing_modules`` builds a **fresh injector per test**
backed by a freshly-created in-memory SQLite database, runs the schema
DDL, and swaps the injector onto ``app.state.injector`` for the
duration of the test. The previous injector is restored in teardown
so legacy tests using the session-level fixtures are unaffected.

``world`` yields a :class:`World` bound to that per-test injector so
case authors can seed and inspect via the same dependency graph the
endpoint handler will resolve.

Both fixtures are exposed via ``tests/endpoints/conftest.py`` so cases
in ``tests/endpoints/`` can request them by name.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector
from httpx import ASGITransport

from tests.community.framework.world import World


# Module-level slot for passing the per-test injector to dependent
# fixtures (``world``) without going through any DI module global.
# The injector is set in ``app_with_testing_modules`` and read by
# ``world`` in the same test scope.
_CURRENT_TEST_INJECTOR: dict[int, Injector] = {}
logger = logging.getLogger(__name__)


@pytest.fixture
def app_with_testing_modules(request) -> FastAPI:
    """Yield the FastAPI ``app`` with a per-test injector attached.

    Steps:
      1. Build a fresh ``test``-profile injector via
         ``build_injector(profile=DeployProfile.TEST)``.
         ``TestingDatabaseModule`` calls ``reset_for_tests()`` so the
         underlying engine is brand new.
      2. Bootstrap the schema on the new engine
         through the database lifecycle hook. Required because the engine is
         in-memory — tables don't survive engine disposal.
      3. Save the prior ``app.state.injector``, attach the per-test
         injector via ``attach_injector(app, injector)``, ``yield app``.
      4. On teardown: restore prior ``app.state.injector`` and dispose
         the per-test engine.

    Note: no process-wide injector global. ``attach_injector(app, X)``
    sets ``app.state.injector`` — the only canonical handle. Tests
    that need the injector outside a request reach for it via this
    fixture's return value or the ``world`` fixture.
    """
    # Endpoint seeds must never write or unlink the developer's ~/.openclaw.
    # Keep the real JSON file loader, but give this test its own local root.
    from agentclaw.community.core.channel import json_config_utils

    monkeypatch = request.getfixturevalue("monkeypatch")
    tmp_path = request.getfixturevalue("tmp_path")
    case = getattr(getattr(request.node, "callspec", None), "params", {}).get("case")
    if getattr(case, "path", None) == "/api/service-bot/publish/ops/publish-symlinks":
        # Keep the versioned artifact written by the preflight seed inside this test.
        monkeypatch.setenv("AIDESKTOP_ROOT", str(tmp_path))
    monkeypatch.setattr(json_config_utils, "_get_local_base_dir", lambda: tmp_path / "openclaw")

    # Lazy imports so this module stays import-light: pulling in
    # ``agentclaw.community.adapters.http.app`` triggers the whole router graph + model
    # registration, which we want done exactly once per test session,
    # not at import time of this conftest module.
    from agentclaw.community.adapters.http.app import app
    from agentclaw.community.di import DeployProfile, build_injector
    from agentclaw.community.plugin_api.database import DatabasePlugin
    from agentclaw.community.plugins.local import database as db_mod
    from agentclaw.community.utils.gateway_principal_config import (
        reset_principal_verifier_config_cache,
    )

    # The public OpenAPI principal verifier is intentionally process-wide in the
    # application. Endpoint cases, however, install per-case signing keys in
    # their seed hooks. Keep those keys from leaking to the next case in the same
    # xdist worker: each test starts from the production boot default (deny) and
    # must opt in by seeding its own verifier config.
    reset_principal_verifier_config_cache()

    # B11 (3.2): honor the active deploy profile so this fixture serves both trees —
    # ``test`` (corp-free) for the community runner, ``corp_test`` (corp doubles) for
    # the corp runner. Both are LOCAL-stub + SQLite; ``TestingDatabaseModule`` is in
    # both columns. Reading the profile via ``detect()`` (env-driven) matches the
    # app.py bootstrap and the conftest wiring.
    injector = build_injector(profile=DeployProfile.detect())

    # Bootstrap through the same lifecycle hook as the running app. Besides
    # creating the schema, SqliteDB.bootstrap() eagerly imports every ORM model
    # owned by the active profile; relying on router import side effects leaves
    # lazily imported repository tables absent from this fresh in-memory DB.
    plugin = injector.get(DatabasePlugin)
    asyncio.run(plugin.bootstrap())
    engine = db_mod._engine
    assert engine is not None, "engine should have been created by database bootstrap"

    # Save the prior ``app.state.injector`` so legacy tests / a bare
    # ``TestClient(app)`` keep seeing the same injector identity after
    # this fixture's teardown.
    prev_app = getattr(app.state, "injector", None)

    attach_injector(app, injector)
    _CURRENT_TEST_INJECTOR[id(request.node)] = injector

    try:
        yield app
    finally:
        from agentclaw.community.core.devices.services.baas_publish_poller import (
            BaasPublishPoller,
        )

        poller = injector.get(BaasPublishPoller)
        poller_stopped = poller.shutdown(timeout_seconds=5)
        _CURRENT_TEST_INJECTOR.pop(id(request.node), None)
        if prev_app is not None:
            attach_injector(app, prev_app)
        # Drop any per-case public principal key installed by a seed hook before
        # another endpoint case reuses this worker process.
        reset_principal_verifier_config_cache()
        # Dispose the per-test engine deterministically; ``reset_for_tests``
        # on the NEXT injector build would do this anyway, but explicit
        # disposal here keeps connection lifecycle observable.
        if not poller_stopped:
            raise RuntimeError(
                "BaasPublishPoller threads did not stop before test database disposal"
            )
        # Same ordering rule for the manager-sync worker loop: its rounds
        # read collaborators through this SQLite engine from a dedicated
        # thread loop, so the lifecycle must be shut down (and prove it
        # stopped) BEFORE the engine is disposed — an in-flight round would
        # otherwise race a disposed StaticPool connection. The default
        # (feature-off) binding is the zero-resource disabled twin and this
        # is a no-op stop; only a case that actually enabled the syncer
        # owns anything here.
        from agentclaw.community.core.bot_collaborator.manager_sync.lifecycle import (
            BotManagerSyncLifecycle,
        )

        syncer_lifecycle = injector.get(BotManagerSyncLifecycle)
        asyncio.run(syncer_lifecycle.shutdown())
        lingering_syncers = [
            thread for thread in threading.enumerate()
            if thread.name.startswith("manager-sync")
        ]
        if lingering_syncers:
            raise RuntimeError(
                "manager-sync worker threads did not stop before test database"
                " disposal"
            )
        # StaticPool shares one SQLite connection with background sessions.
        # Use their lock so disposal cannot race an in-flight query/transaction.
        logger.debug("test.database.dispose stage=waiting engine_id=%s", id(engine))
        with db_mod._session_lock:
            engine.dispose()
        logger.debug("test.database.dispose stage=complete engine_id=%s", id(engine))


@pytest.fixture
def world(request, app_with_testing_modules) -> World:  # noqa: ARG001 — fixture dep
    """Yield a :class:`World` backed by the same injector ``app`` uses.

    Depending on ``app_with_testing_modules`` ensures the per-test
    injector swap has happened by the time ``world.get(...)`` is called.
    The injector is picked up from the per-test slot the parent
    fixture populates — same identity as ``app.state.injector`` so
    ``Injected(...)`` inside route handlers resolves identically.
    """
    injector = _CURRENT_TEST_INJECTOR[id(request.node)]
    return World(injector)


@pytest_asyncio.fixture
async def async_client(
    app_with_testing_modules: FastAPI,
) -> AsyncIterator[httpx.AsyncClient]:
    """An ``httpx.AsyncClient`` driving the per-test app **in-process** (ASGI, no
    socket) — for endpoint tests that must ``await`` (e.g. to drain a handler's
    fire-and-forget ``asyncio.create_task`` work via
    :func:`tests.community.framework.drain_background_tasks`).

    The sync ``TestClient`` can't reliably run a backgrounded task to completion;
    this can, because the client and the app share the test's event loop. Pairs
    with ``world`` (same per-test injector) — seed/assert via ``world``, drive via
    this client. ``base_url`` is a throwaway placeholder; ``ASGITransport`` never
    opens a socket, so the host is never resolved.
    """
    transport = ASGITransport(app=app_with_testing_modules)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        yield client
