from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI

from secbaas.community.adapters.web.bootstrap import initialize_web_routes
from secbaas.community.adapters.web.lifecycle import AsyncCloseableLifecycle
from secbaas.community.adapters.web.route_registrar import RouteRegistrar


class _FakeRouteRegistrar:
    def __init__(self) -> None:
        self.apps: list[FastAPI] = []

    async def register_route(self, app: FastAPI) -> None:
        self.apps.append(app)


@pytest.mark.asyncio
async def test_initialize_web_routes_mounts_all_configured_registrars() -> None:
    app = FastAPI()
    registrar = _FakeRouteRegistrar()
    container = MagicMock()
    container.route_registrars.return_value = [registrar]

    await initialize_web_routes(container, app)

    assert isinstance(registrar, RouteRegistrar)
    assert registrar.apps == [app]


@pytest.mark.asyncio
async def test_async_closeable_lifecycle_closes_resource_on_stop() -> None:
    closed = 0

    class _Resource:
        async def aclose(self) -> None:
            nonlocal closed
            closed += 1

    lifecycle = AsyncCloseableLifecycle(_Resource())

    await lifecycle.start()
    await lifecycle.stop()

    assert closed == 1


@pytest.mark.asyncio
async def test_async_closeable_lifecycle_tolerates_missing_aclose() -> None:
    lifecycle = AsyncCloseableLifecycle(SimpleNamespace())

    await lifecycle.start()
    await lifecycle.stop()
